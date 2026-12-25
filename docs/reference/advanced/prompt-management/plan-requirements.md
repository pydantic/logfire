---
title: "Access and Prerequisites"
description: "What a project needs in order to author, test, and ship prompts in Logfire."
---

# Access and prerequisites

Access to Prompt Management depends on a combination of plan eligibility and gateway availability.

- The feature requires a project on a plan that includes the Logfire **gateway**. Every plan includes it. The gateway is what executes prompt tests and what usage is billed against.
- Running prompts, including batch runs, spends gateway budget.
- Before a prompt can run, the project needs a configured gateway and a gateway API key the current user can access. AI features must also be on for the organization. An organization admin controls that setting in the organization settings.

## Permissions

Prompt Management currently uses variable-level permissions:

| Capability | Permission |
|---|---|
| View templates, scenarios, settings, and run history | `read_variables` |
| Save versions | `write_variables` |
| Promote a version to a label | `write_variables` |
| Execute single runs | `write_variables` |
| Execute batch runs | `write_variables` and `read_datasets` |

Because run history includes model outputs, treat `read_variables` as sensitive if your prompts handle sensitive data.

For pricing details and plan tiers, see [Cost & Usage](../../../logfire-costs.md). For how the gateway itself works (providers, API keys, and spending controls), see the [AI Gateway overview](../gateway/index.md).
