---
title: Authenticate workloads without stored keys
description: Let CI jobs, cloud services, and Kubernetes pods get short-lived Logfire tokens from their own identity instead of a stored API key or write token.
---

Send telemetry, upload build artifacts, and call the Logfire API from CI jobs and cloud workloads without storing a Logfire key anywhere.

A **trust policy** tells Logfire which workloads to trust. A workload, such as a GitHub Actions job, proves who it is with an [OpenID Connect (OIDC)](https://openid.net/developers/how-connect-works/) token that its platform signs. An OIDC token is a short-lived signed statement such as "this is a job in repository `my-org/my-repo` on branch `main`". Logfire checks the signature, compares the statements (called **claims**) with the claims that the policy pins, and returns a Logfire token with the permissions that the policy grants. The Logfire token expires on its own, so there is no secret to rotate or leak.

!!! note "Enterprise and self-hosted only"
    Trust policies are available on the Enterprise plan and on self-hosted deployments. The public API for trust policies is in Beta.

## When to use a trust policy

Use a trust policy wherever a workload can get an OIDC token from its platform and today holds a Logfire API key or write token.

| You want to | Workload | Provider | Scopes to grant |
| --- | --- | --- | --- |
| Send traces from CI runs and test suites | GitHub Actions or GitLab CI job | `github`, `gitlab` | `project:write_otlp` |
| Gate a release on a query, such as an eval score or an error rate | CI job | `github`, `gitlab` | `project:read_otlp` |
| Upload source maps and debug symbols at build time | CI job | `github`, `gitlab` | `project:write_debug_artifacts` |
| Send telemetry from a cloud service | Lambda function, EC2 instance, Cloud Run service | `aws`, `gcp` | `project:write_otlp` |
| Send telemetry from Kubernetes pods | Pod with a projected service-account token | Any OIDC issuer (the cluster) | `project:write_otlp` |
| Call AI models through the [AI Gateway](../ai-observability.md) with a spending limit | Any workload | Any | `project:gateway_proxy` |
| Manage dashboards, alerts, or datasets as code | CI job | `github`, `gitlab` | `project:write_dashboard`, `project:write_alert`, `project:write_datasets` |

Do not use a trust policy when the workload cannot get an OIDC token, such as a developer laptop. Use an [API key](../reference/advanced/use-api-keys.md) or a [write token](create-write-tokens.md) there.

A workload token carries only the scopes that its policy grants, and a policy grants only scopes from the workload allowlist. Today the allowlist holds no scope that creates API keys, write tokens, or read tokens. So a leaked workload token cannot mint a credential that outlives it.

## Before you start

- An organization on the Enterprise plan, or a self-hosted deployment.
- The `write_trust_policy` permission in that organization. Organization admins have it.
- To create policies through the API: an [API key](../reference/advanced/use-api-keys.md) with the `organization:write_trust_policy` scope. A policy can grant only scopes that you, or your API key, hold.

## Set up GitHub Actions

The [`pydantic/logfire-auth-action`](https://github.com/pydantic/logfire-auth-action) action gets an OIDC token from GitHub, exchanges it for a Logfire token, and revokes the Logfire token when the job ends.

### 1. Find your repository IDs

Pin numeric IDs, not names. A renamed owner keeps its ID, and a new repository that reuses a deleted repository's name gets a new ID.

```bash
gh api repos/my-org/my-repo --jq '{repository_id: .id, repository_owner_id: .owner.id}'
```

### 2. Create the policy

In Logfire, open **Settings > Security & access > Trust policies** and select **New trust policy**. Choose **GitHub** as the provider, then fill in:

| Claim | Example | Why |
| --- | --- | --- |
| `repository_owner_id` | `12345` | Required. Only jobs from this owner match. |
| `repository_id` | `67890` | Only jobs from this repository match. |
| `ref` | `refs/heads/main` | Only runs on this branch match. |
| `event_name` or `environment` | `push`, `production` | Stops runs from other events that carry the same ref. |

Select the scopes the job needs, such as `project:write_otlp`, and the project. Keep the token lifetime short: 15 minutes is enough for most jobs.

Logfire always refuses jobs started by `pull_request_target`, because they run with the base repository's identity on code from a fork. For a job that deploys, pin a GitHub environment that has required reviewers.

### 3. Use the action in your workflow

```yaml
permissions:
  contents: read

jobs:
  test:
    runs-on: ubuntu-latest
    permissions:
      contents: read
      id-token: write  # lets the job request a GitHub OIDC token
    steps:
      - id: logfire
        uses: pydantic/logfire-auth-action@v1.2.0
        with:
          organization: my-org
          project: my-project
          scopes: project:write_otlp
      - uses: actions/checkout@v4
      - run: pip install -e ".[test]"
      - run: pytest
        env:
          LOGFIRE_TOKEN: ${{ steps.logfire.outputs.token }}
          LOGFIRE_BASE_URL: ${{ steps.logfire.outputs.logfire_url }}
```

| Input | Default | Use |
| --- | --- | --- |
| `organization` | Required | Your organization slug. |
| `project` | None | Binds the token to one project. Required when the policy covers every project. |
| `scopes` | All policy scopes | A space-separated subset of the policy's scopes. |
| `region` | `us` | `us` or `eu`. See [data regions](../reference/data-regions.md). |
| `url` | None | The base URL of a self-hosted deployment. Overrides `region`. |
| `skip-cleanup` | `false` | Keeps the token valid after the job until it expires. |

The action's outputs are `token`, `expires_in`, `scopes`, `logfire_url`, `traceparent`, and `trace_id`. The token lives for the policy's token lifetime. The action cannot extend it.

### Without the action

Any step can do the exchange itself. The GitHub OIDC token must carry an audience (`aud`) that matches the exchange audience.

```bash
AUD=https://logfire-us.pydantic.dev/my-org/my-project
OIDC_JWT=$(curl -sSf -H "Authorization: Bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \
  "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=$AUD" | jq -r .value)
LOGFIRE_TOKEN=$(curl -sSf https://logfire-us.pydantic.dev/api/oauth/token \
  --data-urlencode 'grant_type=urn:ietf:params:oauth:grant-type:token-exchange' \
  --data-urlencode "subject_token=$OIDC_JWT" \
  --data-urlencode 'subject_token_type=urn:ietf:params:oauth:token-type:jwt' \
  --data-urlencode "audience=$AUD" | jq -r .access_token)
echo "::add-mask::$LOGFIRE_TOKEN"
```

## Other providers

Claim values must match exactly. Every policy must pin at least one claim that identifies the workload's owner:

| Provider | Pin at least one | Notes |
| --- | --- | --- |
| GitHub (`github`) | `repository_owner_id`, `repository_id` | Logfire refuses `pull_request_target` runs. |
| GitLab (`gitlab`) | `namespace_id`, `project_id` | Set the issuer URL for self-managed GitLab. |
| AWS (`aws`) | Any claim, such as `role_arn` or `account_id` | The issuer URL is specific to your AWS account. |
| Google Cloud (`gcp`) | `sub` | The token must have `email_verified: true`. |
| SPIFFE (`spiffe`) | `sub`, a SPIFFE ID | The JWT-SVID may live at most 1 hour. |
| Any OIDC issuer | Any claim | Logfire finds the signing keys through OpenID discovery. Use this for Kubernetes clusters. |

## Exchange a token

A workload sends its OIDC token to `POST /api/oauth/token` with a form-encoded body, as defined by [RFC 8693 (OAuth 2.0 Token Exchange)](https://www.rfc-editor.org/rfc/rfc8693). The request needs no other credential.

| Parameter | Value |
| --- | --- |
| `grant_type` | `urn:ietf:params:oauth:grant-type:token-exchange` |
| `subject_token` | The OIDC token, at most 16 KiB. |
| `subject_token_type` | `urn:ietf:params:oauth:token-type:jwt` or `urn:ietf:params:oauth:token-type:id_token` |
| `audience` | `<base URL>/<organization>` or `<base URL>/<organization>/<project>` |
| `scope` | Optional. A space-separated subset of the policy's scopes. Default: all of them. |

Use the base URL of your region: `https://logfire-us.pydantic.dev` or `https://logfire-eu.pydantic.dev`.

The OIDC token's `aud` claim must equal `audience`, or start with `audience` followed by `/`. The token must carry `iss`, `sub`, `aud`, `iat`, `exp`, and `jti`. A SPIFFE JWT-SVID needs only `iss`, `sub`, `aud`, and `exp`.

The response holds `access_token`, `token_type` (`Bearer`), `expires_in`, `scope`, and `issued_token_type`. There is no refresh token: exchange a new OIDC token when the Logfire token expires. To revoke a token early, send it as the `token` field to `POST /api/oauth/revoke`.

Each workload, identified by its issuer and subject, can make 60 exchanges per hour.

## Scopes a workload can get

| Scope | Allows |
| --- | --- |
| `project:write_otlp` | Send traces, logs, and metrics. |
| `project:read_otlp` | Query trace data. |
| `project:write_debug_artifacts` | Upload, list, and delete source maps, bundles, and native symbols. |
| `project:gateway_proxy` | Send AI model requests through the AI Gateway. |
| `project:read`, `project:write` | View projects, or change their settings. |
| `project:read_dashboard`, `project:write_dashboard` | Read, or create and change, dashboards. |
| `project:read_alert`, `project:write_alert` | Read, or create and change, alerts and SLOs. |
| `project:read_datasets`, `project:write_datasets` | Read, or create and change, datasets. |
| `project:read_variables` | Read managed variables and prompts. |
| `organization:read`, `organization:read_channel`, `organization:auditlog` | Read organization settings, notification channels, and audit logs. |

For `project:gateway_proxy`, a policy can also set AI Gateway spending limits (`spending_limit_daily`, `spending_limit_weekly`, `spending_limit_monthly`, `spending_limit_total`) and `cache_enabled` in `scope_claims`.

## Manage policies with the API

Use the public API base URL of your region: `https://api-us.pydantic.dev/api/v1` or `https://api-eu.pydantic.dev/api/v1`.

Read routes need the `organization:read_trust_policy` scope. Write routes need `organization:write_trust_policy`, and only an API key can call them, because a policy outlives the credential that creates it. A project-scoped API key sees only the policies of its project.

| Method and path | Purpose | Scope |
| --- | --- | --- |
| `GET /trust-policies/` | List policies. Filters: `project_id`, `active`, `provider`, `cursor`, `limit` (1 to 200). | read |
| `GET /trust-policies/grantable-scopes/` | List the scopes that your key can grant. | read |
| `POST /trust-policies/` | Create a policy. | write |
| `GET /trust-policies/{id}/` | Get a policy. | read |
| `PATCH /trust-policies/{id}/` | Change the fields that you send. | write |
| `DELETE /trust-policies/{id}/` | Delete a policy and revoke its tokens. | write |
| `POST /trust-policies/{id}/revoke-tokens/` | Revoke every live token of the policy and keep it active. | write |
| `POST /trust-policies/evaluate/` | Test a set of claims against your policies. Issues no token. | read |
| `GET /trust-policies/exchanges/` | List exchanges, newest first. Filters: `trust_policy_id`, `success`, `scope`, `state`, `start_time`, `end_time`. | read |
| `POST /trust-policies/exchanges/{id}/revoke/` | Revoke one issued token. | write |

A change to `provider`, `claims`, `allowed_algorithms`, or `scopes` revokes the policy's live tokens. So does deactivating (`"active": false`) or deleting the policy.

| Field | Type | Default |
| --- | --- | --- |
| `name` | String, 1 to 128 characters, unique in the organization | Required |
| `provider` | `github`, `gitlab`, `aws`, `gcp`, `spiffe`, or `null` for any OIDC issuer | `null` |
| `issuer` | HTTPS URL of the token issuer | Required, except for `github` and `gcp` |
| `claims` | Object of claim name to exact value, at most 32 entries | Required |
| `scopes` | List of scopes from [the table above](#scopes-a-workload-can-get) | Required |
| `project_id` | UUID of one project, or `null` for every project | `null` |
| `token_ttl_seconds` | 60 to 86400 | 3600 |
| `allowed_algorithms` | `RS256`, `RS384`, `RS512`, `PS256`, `PS384`, `PS512`, `ES256`, `ES384`, `ES512` | `["RS256"]` |
| `scope_claims` | AI Gateway limits for `project:gateway_proxy` | `{}` |

```bash
curl -X POST https://api-us.pydantic.dev/api/v1/trust-policies/ \
  -H "Authorization: Bearer $LOGFIRE_API_KEY" \
  -H 'Content-Type: application/json' \
  -d '{
    "name": "ci-main",
    "provider": "github",
    "claims": {
      "repository_owner_id": "12345",
      "repository_id": "67890",
      "ref": "refs/heads/main",
      "event_name": "push"
    },
    "scopes": ["project:write_otlp"],
    "project_id": "YOUR_PROJECT_ID",
    "token_ttl_seconds": 900
  }'
```

## Verify

1. Run the workflow, or send a test exchange.
2. In Logfire, open the policy under **Settings > Security & access > Trust policies**. The policy page lists each exchange, the workload's subject, and the scopes it received.
3. Open the project's [Live view](../guides/web-ui/live.md). You should see the job's traces within a few seconds.

Before you run a real job, you can test a set of claims with `POST /trust-policies/evaluate/`. It shows which policy matches and why, and issues no token.

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `400 invalid_request` | Logfire did not accept the OIDC token. For security, Logfire gives one message for every cause: an unknown organization or project, a bad signature, an expired token, or no matching policy. | Check the exchanges on the policy page, and test the token's claims with `POST /trust-policies/evaluate/`. Check that the claim values match exactly, including case. |
| `400 invalid_target` | The project in `audience` does not match the policy's project, or `audience` is wrong. | Use `<base URL>/<organization>/<project>` with the same project as the policy. |
| `400 invalid_scope` | You asked for a scope that the policy does not grant. | Remove the scope from the request, or add it to the policy. |
| `403 access_denied` | The organization is suspended, or its plan does not include trust policies. | [Contact us](../help.md). |
| `429 slow_down` | The workload made more than 60 exchanges in one hour. | Wait for the time in the `Retry-After` header. Reuse a Logfire token until it expires. |
| `503 temporarily_unavailable` | An administrator turned off token exchange on a self-hosted deployment. | Ask your administrator. |
| `401` when the job uses the token | The token expired, or someone revoked it or changed the policy. | Exchange a new OIDC token. Raise the policy's token lifetime if jobs run longer than it. |

## Next steps

- [Use API keys](../reference/advanced/use-api-keys.md) for automation that has no OIDC identity.
- [Manage infrastructure as code](infrastructure-as-code.md) with a workload token from CI.
- [Upload source maps](browser-source-maps.md) from a build job.
