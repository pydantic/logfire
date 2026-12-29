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

A workload token carries only the scopes that its policy grants, and a policy can grant only the scopes [listed below](#scopes-a-workload-can-get).

## Before you start

- An organization on the Enterprise plan, or a self-hosted deployment.
- The `write_trust_policy` permission in that organization. Organization admins have it.
- To create policies through the API: an [API key](../reference/advanced/use-api-keys.md) with the `organization:write_trust_policy` scope. A policy can grant only scopes that you, or your API key, hold.

An organization can have 100 active policies and 1,000 in total.

## Set up GitHub Actions

The [`pydantic/logfire-auth-action`](https://github.com/pydantic/logfire-auth-action) action gets an OIDC token from GitHub, exchanges it for a Logfire token, and revokes the Logfire token when the job ends.

### 1. Find your repository IDs

Pin numeric IDs, not names. A renamed owner keeps its ID, and a new repository that reuses a deleted repository's name gets a new ID.

```bash
gh api repos/my-org/my-repo --jq '{repository_id: .id, repository_owner_id: .owner.id}'
```

### 2. Create the policy

In Logfire, open **Settings > Security & access > Trust policies** and select **New trust policy**. Choose **GitHub Actions** as the provider. Under **Repository**, trust one repository or every repository of an owner. Then add claims under **Additional claims (optional)** to narrow the match:

| Claim | Example | Why |
| --- | --- | --- |
| `repository_id` | `67890` | Only jobs from this repository match. |
| `repository_owner_id` | `12345` | Only jobs from this owner match. Add it to a `repository_id` policy to stop trusting a repository that moves to another owner. |
| `ref` | `refs/heads/main` | Only runs on this branch match. |
| `event_name` or `environment` | `push`, `production` | Only runs from this event, or jobs in this environment, match. |
| `job_workflow_ref` | `my-org/ci/.github/workflows/release.yml@refs/heads/main` | Only jobs that call this reusable workflow, at this ref, match. |

Do not pin `sub`. GitHub changes its format for new and renamed repositories to include the owner and repository IDs, so a policy that pins the old `sub` stops matching.

Under **Access**, select what the job needs, such as **Send telemetry**. To pick single scopes, such as `project:write_otlp`, open **Advanced** and use **Scopes**. Under **Project**, choose the project. Keep **Token lifetime (seconds)** short: 900 (15 minutes) is enough for most jobs.

!!! warning "Pin the event or the environment, not only the branch"
    `ref` alone does not prove that someone you trust started the run. Some events, such as `issue_comment` and `workflow_run`, run on the default branch even when an outside contributor triggers them. Pin `event_name` (for example `push`) or a GitHub environment with required reviewers as well as `ref`.

Logfire always refuses jobs started by `pull_request_target`, because they can run code from a fork with the base repository's identity.

If your GitHub Enterprise Cloud account uses a custom issuer URL (`https://token.actions.githubusercontent.com/<enterprise>`), choose **Other OIDC issuer** instead, and pin `repository_id` and `event_name` yourself. Logfire applies the GitHub rules above only to the default issuer.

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
      - run: pip install pytest logfire
      - run: pytest
        env:
          LOGFIRE_TOKEN: ${{ steps.logfire.outputs.token }}
          LOGFIRE_BASE_URL: ${{ steps.logfire.outputs.logfire-url }}
          TRACEPARENT: ${{ steps.logfire.outputs.traceparent }}  # one trace per workflow run
```

With `LOGFIRE_TOKEN` set in CI, the [pytest integration](../integrations/pytest.md) traces the test run.

| Input | Default | Use |
| --- | --- | --- |
| `organization` | Required unless `audience` is set | Your organization slug. |
| `project` | None | Binds the token to one project. Must match the policy's project, if it has one. |
| `scopes` | All policy scopes | A space-separated subset of the policy's scopes. |
| `region` | `us` | `us` or `eu`. See [data regions](../reference/data-regions.md). |
| `url` | None | The base URL of a self-hosted deployment. Overrides `region`. |
| `audience` | Built from `url`, `organization`, and `project` | A full exchange audience. Replaces `organization` and `project`. |
| `skip-cleanup` | `false` | Keeps the token valid after the job until it expires. |

The action's outputs are `token`, `expires-in`, `scopes`, `logfire-url`, `traceparent`, and `trace-id`. The token lives for the policy's token lifetime. The action cannot extend it.

### Without the action

Any step can do the exchange itself. The GitHub OIDC token must carry an audience (`aud`) that matches the exchange audience.

```bash
AUD=https://logfire-us.pydantic.dev/my-org/my-project
OIDC_JWT=$(curl -sSf -G -H "Authorization: Bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \
  "$ACTIONS_ID_TOKEN_REQUEST_URL" --data-urlencode "audience=$AUD" | jq -r .value)
LOGFIRE_TOKEN=$(curl -sSf https://logfire-us.pydantic.dev/api/oauth/token \
  --data-urlencode 'grant_type=urn:ietf:params:oauth:grant-type:token-exchange' \
  --data-urlencode "subject_token=$OIDC_JWT" \
  --data-urlencode 'subject_token_type=urn:ietf:params:oauth:token-type:jwt' \
  --data-urlencode "audience=$AUD" | jq -r .access_token)
echo "::add-mask::$LOGFIRE_TOKEN"
```

## Set up GitLab CI

GitLab issues an ID token to any job that asks for one in `id_tokens`.

1. On the project's overview page, copy the **Project ID**.
2. In Logfire, select **New trust policy** and choose **GitLab CI** as the provider. For GitLab.com, the **Issuer URL** is `https://gitlab.com`. For self-managed GitLab, use your instance URL.
3. Under **Project**, choose **One project** and enter the project ID. Under **Additional claims (optional)**, pin `ref_protected` to `true`, or a protected `environment`. In GitLab, `ref` is the short branch name, such as `main`.
4. Choose the access, the project, and the token lifetime, as for GitHub.

```yaml
test:
  id_tokens:
    LOGFIRE_ID_TOKEN:
      aud: https://logfire-us.pydantic.dev/my-org/my-project
  script:
    - |
      export LOGFIRE_TOKEN=$(curl -sSf https://logfire-us.pydantic.dev/api/oauth/token \
        --data-urlencode 'grant_type=urn:ietf:params:oauth:grant-type:token-exchange' \
        --data-urlencode "subject_token=$LOGFIRE_ID_TOKEN" \
        --data-urlencode 'subject_token_type=urn:ietf:params:oauth:token-type:jwt' \
        --data-urlencode 'audience=https://logfire-us.pydantic.dev/my-org/my-project' | jq -r .access_token)
    - pytest
```

The `aud` in `id_tokens` must equal the `audience` of the exchange. In a merge request pipeline, `project_id` is the ID of the source project, so pipelines from a fork do not match a policy pinned to your project.

## Set up Kubernetes

A pod proves its identity with a projected service account token, signed by the cluster. Create the policy with **Other OIDC issuer** as the provider:

1. Set **Issuer URL** to your cluster's service account issuer. It must serve OpenID discovery (`/.well-known/openid-configuration`) over public HTTPS, because Logfire fetches the signing keys from there.
2. Under **Required claims**, pin `sub` to `system:serviceaccount:<namespace>:<service account>`.

Mount a token with Logfire as its audience:

```yaml
spec:
  serviceAccountName: my-app
  containers:
    - name: app
      volumeMounts:
        - name: logfire-token
          mountPath: /var/run/secrets/logfire
          readOnly: true
  volumes:
    - name: logfire-token
      projected:
        sources:
          - serviceAccountToken:
              audience: https://logfire-us.pydantic.dev/my-org/my-project
              expirationSeconds: 600
              path: token
```

The kubelet refreshes the token before it expires, so read the file again for each exchange. Send its contents as the `subject_token`, as in [Exchange a token](#exchange-a-token), and exchange again when the Logfire token expires. The token must carry a `jti` claim, which Kubernetes adds by default from version 1.30.

## Set up AWS

An AWS workload, such as a Lambda function or an EC2 instance, gets a signed token for its IAM role from AWS STS (Security Token Service) with [outbound identity federation](https://docs.aws.amazon.com/IAM/latest/UserGuide/id_roles_providers_outbound_getting_started.html).

1. Turn on outbound identity federation once for the account, and note the issuer URL that it prints:

    ```bash
    aws iam enable-outbound-web-identity-federation
    ```

2. In Logfire, create a policy with **AWS** as the provider. Set **Issuer URL** to the account's issuer, such as `https://abc123.tokens.sts.global.api.aws`. Under **Required claims**, pin `role_arn` to the role's ARN, such as `arn:aws:iam::123456789012:role/ingest`. AWS sends the role ARN, not the assumed-role session ARN. You can also pin `account_id`, `org_id`, `region`, `lambda_function_arn`, or `ec2_instance_arn`.
3. Let the role call `sts:GetWebIdentityToken`, and limit the audience with the `sts:IdentityTokenAudience` condition key.
4. Get a token from a regional STS endpoint, and exchange it as in [Exchange a token](#exchange-a-token):

    ```bash
    OIDC_JWT=$(aws sts get-web-identity-token \
      --region us-east-1 --endpoint-url https://sts.us-east-1.amazonaws.com \
      --audience https://logfire-us.pydantic.dev/my-org/my-project \
      --signing-algorithm RS256 --duration-seconds 300 \
      --query WebIdentityToken --output text)
    ```

A policy allows `RS256` by default. To sign with `ES384` instead, add `ES384` to the policy's allowed algorithms.

## Set up Google Cloud

Code on Compute Engine, Cloud Run, or Cloud Functions gets an ID token for its attached service account from the metadata server.

1. Find the service account's unique ID. Unlike the email, it never moves to another account:

    ```bash
    gcloud iam service-accounts describe ingest@my-project.iam.gserviceaccount.com --format='value(uniqueId)'
    ```

2. In Logfire, create a policy with **Google Cloud Workload Identity** as the provider. Under **Account**, enter the ID as **Unique ID**.
3. Get a token with `format=full`, so that it carries the `email_verified` claim that Logfire requires, and exchange it as in [Exchange a token](#exchange-a-token):

    ```bash
    OIDC_JWT=$(curl -sSf -H 'Metadata-Flavor: Google' \
      'http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity?audience=https://logfire-us.pydantic.dev/my-org/my-project&format=full')
    ```

For a GKE pod with its own Kubernetes service account, follow [Set up Kubernetes](#set-up-kubernetes).

## Other providers

Claim values must match exactly. Every policy must pin at least one claim besides the issuer, and some providers need a specific one:

| Provider | Pin at least one | Notes |
| --- | --- | --- |
| GitHub (`github`) | `repository_owner_id`, `repository_id` | Logfire refuses `pull_request_target` runs. |
| GitLab (`gitlab`) | `namespace_id`, `project_id` | The issuer is `https://gitlab.com`, or your own URL for self-managed GitLab. |
| AWS (`aws`) | Any claim, such as `role_arn` or `account_id` | See [Set up AWS](#set-up-aws). |
| Google Cloud (`gcp`) | `sub` | The token must have `email_verified: true`. See [Set up Google Cloud](#set-up-google-cloud). |
| SPIFFE (`spiffe`) | `sub`, a SPIFFE ID | The JWT-SVID (the SPIFFE identity token) may live at most 1 hour. A default SPIRE server signs with ES384. Through the API, set `allowed_algorithms` to `["ES256", "ES384"]`. |
| Any OIDC issuer | Any claim | Logfire finds the signing keys through OpenID discovery, so the issuer must serve it over public HTTPS. Use this for Kubernetes clusters. |

SPIFFE (Secure Production Identity Framework for Everyone) is in early access. If the form does not offer it, create the policy with the API.

## Keep a policy safe

A trust policy works like an API key that only one workload can use. Protect what can use it:

- Anyone who can change the workflow, pipeline, or pod can use the policy. Protect those with branch protection, code review, and protected environments.
- The OIDC token is a credential until it expires. Do not print it or pass it to untrusted steps.
- Pin IDs, not names, and pin as many claims as the workload allows. A policy matches every token whose claims include all of its claims.
- Grant only the scopes the workload needs, and keep the token lifetime short.
- A trust policy proves who sent the data, not that the code was safe.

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

Each workload, identified by its issuer and subject, can make 60 exchanges per hour. Each IP address can make 20 exchanges per minute and 100 per hour.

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
| `project:read_workflow`, `project:write_workflow`, `project:trigger_workflow` | Read, change, or start workflows. |
| `project:execute_agent_sandboxes` | Run code in the project's agent sandboxes. |
| `project:read_fleet` | Read Fleet Collector policies and installations. |
| `organization:read`, `organization:auditlog` | Read organization settings and audit logs. |
| `organization:read_channel`, `organization:write_channel` | Read, or create and change, notification channels. |
| `organization:read_trust_policy` | Read trust policies and their exchanges. |

These admin scopes manage access itself, and some create credentials that outlive the workload token:

| Scope | Allows |
| --- | --- |
| `organization:create_api_key`, `organization:read_api_key` | Create, or read, API keys. |
| `organization:create_project` | Create projects. |
| `organization:write_trust_policy` | Create, change, and delete trust policies, and revoke workload tokens. |
| `project:enroll_fleet`, `project:manage_fleet` | Enroll Fleet hosts and issue their write tokens, or manage enrollment keys and installations. |

A policy that grants an admin scope must have a token lifetime of 900 seconds (15 minutes) or less. Logfire refuses to save it otherwise. Grant an admin scope only to a workload that you would trust with an API key.

A policy cannot grant `project:write_token` or `project:read_token`, because those create tokens that never expire.

For `project:gateway_proxy`, a policy can also set AI Gateway spending limits in whole US dollars and turn caching on or off:

```json
"scope_claims": {
  "project:gateway_proxy": {"spending_limit_daily": 50, "spending_limit_monthly": 500, "cache_enabled": true}
}
```

The other limit fields are `spending_limit_weekly` and `spending_limit_total`. A limit of 0 means no limit. An update that removes a limit fails with `409`. To drop every limit, remove `project:gateway_proxy`.

## Manage policies with the API

Use the public API base URL of your region: `https://api-us.pydantic.dev/api/v1` or `https://api-eu.pydantic.dev/api/v1`.

Read routes need the `organization:read_trust_policy` scope. Write routes need `organization:write_trust_policy` and an API key or a workload token. They refuse a user's OAuth token, because a policy outlives the credential that creates it. A project-scoped API key sees only the policies of its project.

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
| `GET /trust-policies/exchanges/` | List exchanges, newest first. Filters: `trust_policy_id`, `success`, `scope`, `state`, `start_time`, `end_time`, `cursor`, `limit` (1 to 500). | read |
| `POST /trust-policies/exchanges/{id}/revoke/` | Revoke one issued token. | write |

A change to `provider`, `issuer`, `claims`, `allowed_algorithms`, or `scopes` revokes the policy's live tokens. So does deactivating (`"active": false`) or deleting the policy. Logfire refuses a revoked token at once. During a rare cache outage, the API can accept it for up to 5 more minutes.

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
| `scope_claims` | [AI Gateway limits](#scopes-a-workload-can-get) for `project:gateway_proxy` | `{}` |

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
2. In Logfire, open the policy under **Settings > Security & access > Trust policies**. The policy page lists each exchange with its result, the scopes, and the reason for any failure.
3. Open the project's [Live view](../guides/web-ui/live.md). You should see the job's traces within a few seconds.
4. Delete the API key or write token that the workload used before, and remove it from the CI secrets. Until you do, it still works.

Before you run a real job, you can test a set of claims with `POST /trust-policies/evaluate/`. It shows which policy matches and why, and issues no token.

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `400 invalid_request` | Logfire did not accept the OIDC token. For security, Logfire gives the same message for every failure before it checks the signature: an unknown organization or project, a project that the policy is not bound to, a bad signature, or no matching policy. Other causes, such as an expired token or a missing claim, have their own message. | If a policy matched, its page shows the failed exchange and the reason. Otherwise test the token's claims with `POST /trust-policies/evaluate/`, and check that the claim values match exactly. |
| `400 invalid_target` | `audience` does not start with your region's base URL, names no organization, or has more than two path segments after it, or the OIDC token's `aud` does not match `audience`. | Use `<base URL>/<organization>` or `<base URL>/<organization>/<project>`, and request the OIDC token with the same audience. |
| `400 invalid_scope` | You asked for a scope that the policy does not grant. | Remove the scope from the request, or add it to the policy. |
| `403 access_denied` | The organization is suspended, or its plan does not include trust policies. | [Contact us](../help.md). |
| `429` | The workload made more than 60 exchanges in one hour (`slow_down`), or its IP address passed the per-IP limit. | Wait for the time in the `Retry-After` header. Reuse a Logfire token until it expires. |
| `503` | Logfire cannot check the per-IP rate limit for a moment, or token exchange is turned off on this deployment (`temporarily_unavailable`). | Retry after the time in the `Retry-After` header. If it persists on a self-hosted deployment, ask your administrator. |
| `401` when the job uses the token | The token expired, or someone revoked it or changed the policy. | Exchange a new OIDC token. Raise the policy's token lifetime if jobs run longer than it. |

## Next steps

- [Use API keys](../reference/advanced/use-api-keys.md) for automation that has no OIDC identity.
- [Manage infrastructure as code](infrastructure-as-code.md).
- [Upload source maps](browser-source-maps.md) from a build job.
