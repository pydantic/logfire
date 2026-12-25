---
title: "SSO Setup (Enterprise Cloud)"
description: "Step-by-step guide to configure Single Sign-On (SSO) for Logfire Enterprise Cloud. Supports Microsoft Entra ID, Okta, and Keycloak OIDC providers."
---

# SSO Setup

Logfire Enterprise Cloud supports Single Sign-On (SSO) through Microsoft Entra ID, Okta, and Keycloak OIDC providers. Under the hood, Logfire uses [Dex](https://github.com/dexidp/dex), an open-source OIDC gateway.

This guide uses **Microsoft Azure Entra ID** as an example, but the general steps (registering an OIDC app, obtaining a Client ID, Client Secret, and Issuer URL, then connecting it in Logfire) also apply to Keycloak. If you use Okta, follow [Set up Okta](#set-up-okta) in place of Steps 2 to 6.

!!! note "Enterprise plan required"
    SSO is available on **Enterprise Cloud**, **Enterprise Dedicated**, and **Enterprise Self-Hosted** deployments. On Logfire Cloud, ensure your organization has Enterprise Cloud enabled before proceeding. [Contact sales](mailto:sales@pydantic.dev) if you need to upgrade.

!!! note "Self-hosted Logfire"
    For self-hosted deployments, configure SSO in your Helm values through Dex. See the [self-hosted SSO provider examples](../reference/self-hosted/examples.md#sso-provider-examples).

!!! tip "We Recommend Doing This on a Call"
    SSO configuration involves coordinating between Logfire and your identity provider's admin portal, and it's easy to miss a step. We strongly recommend scheduling a setup call with the Logfire team. Reach out to [support@pydantic.dev](mailto:support@pydantic.dev) to arrange this.

---

## Prerequisites

- **Enterprise Cloud** plan enabled on your Logfire organization
- **Admin access** to your Logfire organization settings
- **Admin access** to Microsoft Azure Entra ID (to create and configure an app registration)

---

## Provider Setup References

Use the Redirect URI from Logfire in Step 1 when your identity provider asks for a callback URL, sign-in redirect URI, or allowed callback URL.

- **Microsoft Entra ID**: [Register an application](https://learn.microsoft.com/en-us/entra/identity-platform/quickstart-register-app) and [add a redirect URI](https://learn.microsoft.com/en-us/entra/identity-platform/how-to-add-redirect-uri).
- **Okta**: [Create an OIDC web app integration](https://developer.okta.com/docs/guides/sign-into-web-app-redirect/main/).
- **Keycloak**: [Create an OpenID Connect client](https://www.keycloak.org/docs/latest/server_admin/index.html#_oidc_clients).

If you need a provider that is not listed here, contact [support@pydantic.dev](mailto:support@pydantic.dev).

---

## Step 1: Find the Redirect URI in Logfire

1. Log in to Logfire and switch to your **Enterprise Cloud organization**.
2. Go to **Settings** in the left-hand menu.
3. Select **Single sign-on**.
4. Click **Add identity provider**. Copy the **Redirect URI** that the dialog shows, for example `https://logfire-us.pydantic.dev/auth-api/callback`. You will need it when you configure the app in your identity provider.

---

## Step 2: Create an App Registration in Azure Entra ID

1. Sign in to the [Azure portal](https://portal.azure.com) as an admin.
2. Navigate to **Microsoft Entra ID** → **App registrations** → **New registration**.
3. Give the app a name (e.g., `Logfire SSO`).
4. Under **Supported account types**, select the option appropriate for your organization (typically *Accounts in this organizational directory only*).
5. Under **Redirect URI**, choose **Web** (not Single-page application) and paste the Redirect URI copied from Logfire.
6. Click **Register**.

---

## Step 3: Create a Client Secret

1. In your new app registration, go to **Certificates & secrets** → **New client secret**.
2. Add a description and choose an expiry period.
3. Click **Add** and immediately **copy the secret value**. It will not be shown again.

---

## Step 4: Collect Required Values from Azure

From your app registration, gather the following:

| Value | Where to Find It |
|---|---|
| **Client ID** | App registration **Overview** page → *Application (client) ID* |
| **Client Secret** | The value you just created in Step 3 |
| **Tenant ID** | App registration **Overview** page → *Directory (tenant) ID* |

---

## Step 5: Configure the OIDC Provider in Logfire

1. Return to **Logfire** → **Org settings** → **Security & access** → **SSO**.
2. Click **Add identity provider** and select **Azure** (Microsoft Entra ID).
3. Fill in the fields:
   - **Client ID**: your Azure Client ID
   - **Client Secret**: your Azure Client Secret
   - **Issuer**: `https://login.microsoftonline.com/{tenant-id}/v2.0`
     *(replace `{tenant-id}` with your actual Tenant ID)*
4. Click **Submit**.

---

## Step 6: Connect Entra ID

After submitting, click the **Connect** button next to the Entra ID provider.

A request will be sent to your Azure admin for approval. The Azure admin should approve this in the Entra ID admin center. Once approved, the identity provider status will update to **Linked**.

---

## Set up Okta

Follow these steps in place of Steps 2 to 6 if your team signs in with Okta. You need admin access to the Okta Admin Console.

### Create the app integration in Okta

1. In the Okta Admin Console, go to **Applications → Applications** and click **Create App Integration**.
2. Select **OIDC - OpenID Connect** as the sign-in method and **Web Application** as the application type. Click **Next**.
3. Give the app a name, for example `Logfire`.
4. Under **Grant type**, keep **Authorization Code** selected.
5. Under **Sign-in redirect URIs**, paste the Redirect URI from Step 1.
6. Under **Assignments**, select **Limit access to selected groups** and choose the groups that should use Logfire. Okta refuses sign-in for anyone who is not assigned to the app.
7. Click **Save**. On the app's **General** tab, copy the **Client ID** and the **Client secret**.

### Add the Okta provider in Logfire

1. In Logfire, go to **Settings → Single sign-on** and click **Add identity provider**.
2. Fill in the fields:
    - **Provider name**: the name your team sees on the sign-in button, for example `Okta`.
    - **OIDC provider type**: **Okta**.
    - **Client ID** and **Client secret**: the values from the Okta app.
    - **Issuer**: your Okta domain with `https://` and nothing after it, for example `https://example.okta.com`.
3. Click **Add provider**.

!!! warning "Enter the issuer exactly"
    Logfire saves the issuer without checking it. A wrong issuer fails only when someone signs in. Do not add `/.well-known/openid-configuration`, and do not leave out `https://`.

    If your Okta org uses a custom authorization server, its issuer ends in `/oauth2/<server-id>`. You can use that issuer instead, but you must then configure the groups claim on that authorization server. See [SSO group mappings](sso-group-mappings.md).

### Sign in from the Okta dashboard

By default, the app does not appear on your team's Okta dashboard. To add a tile that opens Logfire:

1. On the app's **General** tab, find the **Login** section and click **Edit**.
2. Set **Login initiated by** to **Either Okta or App**. With **App Only**, Okta shows no tile.
3. Under **Application visibility**, make sure **Do not display application icon to users** is cleared.
4. Set **Initiate login URI** to your organization's sign-in page, for example `https://logfire-us.pydantic.dev/login/{org-name}`.
5. Click **Save**.

The tile opens your organization's sign-in page, and the person clicks the Okta button there. To skip that click, the tile can open the direct sign-in URL of your provider, `https://logfire-us.pydantic.dev/auth/{provider-id}`. Logfire does not show the provider ID in Settings yet, so contact [Logfire support](mailto:support@pydantic.dev) to get it.

---

## Step 7: Test the SSO Login

1. Log out of Logfire.
2. Navigate to your organization's SSO login URL. Use the URL for the region your Logfire organization is hosted in:
   ```
   https://logfire-us.pydantic.dev/login/{org-name}
   https://logfire-eu.pydantic.dev/login/{org-name}
   ```
   *(replace `{org-name}` with your organization's handle)*

    !!! tip "Which region?"
        The org admin who set up SSO will let your team know which region URL to use. SSO is configured in a specific region, so the regional URL is the canonical sign-in URL for your team.

3. Click the button that shows your **Provider name**, for example **Okta**, and verify you can log in successfully with your corporate credentials.

---

## Step 8: Invite Team Members

1. Go to your Enterprise Cloud organization in Logfire.
2. Navigate to **Org settings** → **Members** and select **Invite team member**.
3. Create an invite link (set it to never expire for convenience if you plan to share it in internal documentation).
4. Share the **invite link** with your team. If users are not already authenticated, it will automatically redirect them to your SSO login page.

Logfire creates a person's account the first time they sign in through SSO. Assigning someone to the app in your identity provider does not create an account by itself. The account then needs access to your organization, from an invite or from a [group mapping](sso-group-mappings.md).

!!! warning "Group mappings override invites"
    If your provider has group mappings, the mappings decide access each time a person signs in through SSO. A person who accepts an invite but is not in a mapped group loses access at their next SSO sign-in. See [SSO group mappings](sso-group-mappings.md).

After sign-in, Logfire opens the person's default organization. If they have not chosen one, Logfire opens their personal organization, or the first organization they joined if they have no personal organization. To change it, the person opens the organization picker and clicks **Set as default** next to your organization.

---

## Managing Existing Authentication Providers

During the transition, existing login methods (e.g., Google, GitHub) remain active, so current users are not disrupted.

Once your team has successfully migrated to Entra ID SSO:

- You can **disconnect** individual login methods from **Org settings** → **Security & access** → **SSO**.
- Advise team members to use the SSO login URL going forward. If other providers are still enabled, users may inadvertently log in with their personal accounts instead.

### Linking Accounts for Existing Users

Users who joined the organization before SSO was configured need to connect their existing account to the new identity provider. For example, if a user previously logged in with GitHub and the organization has now set up Azure Entra ID:

1. The user logs in with **GitHub** (their existing provider).
2. They navigate to **Organization Settings** → **Account connections**.
3. They connect their account to **Azure Entra ID**.
4. After linking, the user can log in with either GitHub or Azure.

!!! warning "Existing Users and Email Addresses"
    Users who previously signed up with a different email (e.g., a personal Gmail) will appear with that email in Logfire. To update an email address to a corporate address, the user can go to **Account Settings** → **Emails** (`https://logfire.pydantic.dev/settings/emails`) and add their corporate email.

---

## Troubleshooting

**The Okta tile does not appear on the Okta dashboard.** The app is set to **Login initiated by: App Only**, the icon is hidden, or the person is not assigned to the app. See [Sign in from the Okta dashboard](#sign-in-from-the-okta-dashboard).

**Sign-in fails with an error right after the person clicks the provider button.** The issuer is often the cause. Open the provider in **Settings → Single sign-on**, click **Edit**, and correct the **Issuer**. For Okta it is `https://` followed by your Okta domain, with nothing after it. For Entra ID it is `https://login.microsoftonline.com/{tenant-id}/v2.0`.

**A person signs in but lands in another organization, or Logfire asks them to create one.** Logfire opened their default organization, or they have no access to yours. Check **Organization settings → Members**. If they are not listed and your provider has group mappings, open **View sign-in diagnostics** for the provider. See [SSO group mappings](sso-group-mappings.md#troubleshooting).

**A person lost access to the organization after an SSO sign-in.** A group mapping removed them because none of their groups matched. See [SSO group mappings](sso-group-mappings.md#troubleshooting).

---

## Summary

| Step | Action |
|---|---|
| 1 | Copy the Redirect URI from Logfire Settings → Single sign-on |
| 2 | Create a **Web** app registration in Azure Entra ID with that Redirect URI |
| 3 | Generate a Client Secret in Azure |
| 4 | Collect Client ID, Client Secret, and Tenant ID |
| 5 | Add Azure OIDC provider in Logfire with Issuer URL `https://login.microsoftonline.com/{tenant-id}/v2.0` |
| 6 | Connect Entra ID and approve the request in Azure |
| 7 | Test SSO login via your region's URL: `https://logfire-us.pydantic.dev/login/{org-name}` or `https://logfire-eu.pydantic.dev/login/{org-name}` |
| 8 | Share the invite link with your team (redirects to SSO login if unauthenticated) |

---

**See also:** [SSO group mappings](sso-group-mappings.md), to give access from identity provider groups. [Provision group access with SCIM](../scim-provisioning.md), the System for Cross-domain Identity Management standard your identity provider uses to synchronize group membership, and [Enterprise Plan Overview](../enterprise.md)
