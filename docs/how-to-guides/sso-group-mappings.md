---
title: "Give SSO users access with group mappings"
description: "Map identity provider groups to Logfire roles so single sign-on (SSO) users get the right organization and project access each time they sign in."
---

# SSO group mappings

Give people access to your Logfire organization from the groups they already belong to in your identity provider (IdP), such as Okta or Microsoft Entra ID. You add a person to a group in your IdP, and Logfire gives them the mapped role the next time they sign in through single sign-on (SSO).

A group mapping connects one IdP group to a Logfire role. The organization role applies to every project. You can also set a different role for specific projects.

!!! warning "A mapping can remove access"
    After you save a mapping, the mapping decides who belongs to the organization. Each time a person signs in through that SSO provider, Logfire does all of these things:

    - It adds the person to the organization with the mapped role if one of their groups is mapped.
    - It sets their role to the mapped role. This can lower an admin to a member.
    - It removes them from the organization if none of their groups is mapped. This applies to admins and to people who just accepted an invite.

    Logfire never removes the last admin of an organization this way. Sign-in with Google, GitHub, or an email code does not run this sync.

---

## Prerequisites

- An SSO provider is set up for your organization. See [SSO Setup](sso-setup.md).
- **Admin access** to your Logfire organization.
- **Admin access** to your IdP, to make it send groups to Logfire.

---

## Step 1: Make your identity provider send groups

Logfire reads the groups from the `groups` claim of the ID token (the signed record of who signed in, which your IdP sends to Logfire). Most IdPs do not send groups until you turn this on.

### Okta

1. In the Okta Admin Console, open **Applications → Applications** and select your Logfire app.
2. On the **Sign On** tab, find **OpenID Connect ID Token** and click **Edit**.
3. Set **Groups claim type** to **Filter**.
4. Set the claim name to `groups`, and add a filter that matches only the groups you will map. For example, **Equals** `Logfire Users`.
5. Click **Save**.

Okta sends group **names**, such as `Logfire Users`. It does not send group IDs, such as `00g1abcd2EFGH3ijk4l5`.

Keep the filter narrow. A filter such as **Matches regex** `.*` sends every group the person belongs to. Okta rejects the sign-in when more than 100 groups match the filter.

If your issuer uses a custom authorization server (an issuer that ends in `/oauth2/<server-id>`), the filter above does not apply. Add a `groups` claim to that authorization server instead, and include it in the ID token.

### Microsoft Entra ID

1. In your app registration, open **Token configuration** and click **Add groups claim**.
2. Select the group types to send, and save.

Entra sends group **object IDs**, such as `0a5f0e39-b848-4f1a-9c2d-e3f4a5b6c7d8`, unless you change the claim format. If a person belongs to more than 200 groups, Entra sends no groups at all.

---

## Step 2: Check which groups Logfire receives

Do this before you add a mapping. A mapping that does not match removes people from the organization.

1. Ask one person to sign out of Logfire and sign in again through your SSO provider.
2. In Logfire, go to **Organization settings → Single sign-on**.
3. In the row for your provider, click **View sign-in diagnostics**.
4. Find the sign-in. The **Groups sent** column shows the exact values your IdP sent.

If **Groups sent** is empty, go back to Step 1. Do not add a mapping yet.

---

## Step 3: Add the mapping

1. In **Organization settings → Single sign-on**, click **Manage group mappings** in the row for your provider.
2. Add a mapping:
    - **Group Identifier**: copy the value from **Groups sent**. It must match exactly, including case and spaces.
    - **Organization Role**: the role that members of this group get.
    - Optionally, add a different role for specific projects.
3. Save the mappings.

**Restrict login to mapped groups** blocks sign-in through this provider for anyone who is not in a mapped group. Leave it off until the mapping works for everyone who needs access.

---

## Verify

Ask a person in the mapped group to sign in through SSO. Then open **View sign-in diagnostics** again. You should see their sign-in with the verdict **Matched**, and the person should appear under the organization's members with the mapped role.

---

## Troubleshooting

Each sign-in through the provider appears in **View sign-in diagnostics** with one of these verdicts:

| Verdict | What it means | What to do |
|---|---|---|
| **Matched** | At least one group matched a mapping. | Nothing. Access follows the mapping. |
| **No groups in claim** | The IdP sent no groups. If a mapping exists, the person was removed from the organization. | Make the IdP send groups ([Step 1](#step-1-make-your-identity-provider-send-groups)). For Okta, also open the provider in Logfire, click **Edit**, and save it again. Saving makes Logfire request the groups from Okta. |
| **Groups not mapped** | The IdP sent groups, but none matches a mapping. The person was removed from the organization. | Compare **Groups sent** with each **Group Identifier**. A common cause is an Okta group ID in the mapping when Okta sends names, or a group name when Entra sends object IDs. |
| **No mapping configured** | The provider has no mapping. Group access is not in use. | Nothing, unless you want to use group mappings. |

**A person lost access right after they accepted an invite.** The mapping decided their access on their next SSO sign-in. Add them to a mapped group in your IdP, then ask them to sign in through SSO again. You do not need a new invite.

**An admin lost access, and no other admin can sign in.** Ask any remaining admin to fix or delete the mapping, then invite the person again. If no admin can sign in, contact [Logfire support](mailto:support@pydantic.dev).

---

**See also:** [SSO Setup](sso-setup.md) and [Organizations, projects, and members](../guides/web-ui/organizations-and-projects.md).
