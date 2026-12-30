# Managing Feature Flags in the Logfire UI

Create and change your feature flags and runtime config on the **Feature Flags** page, without any code changes. Open **Product & Behavior → Feature Flags** in the sidebar of your project.

A flag can hold more than on or off: a number, a text value, or JSON config such as model routing. Every flag is a [managed variable](index.md) in the SDK, so the name of the flag in the UI is the name you pass to `logfire.var()`.

The page has three tabs:

- **Flags**: browse, create, and manage your flags, including the variables that back your [prompts](../prompt-management/index.md)
- **Types**: define reusable JSON schemas for config values
- **Experiments**: compare two values of a flag

![Feature Flags list](../images/variables-list.png)

Search by name, filter by type or status, or change how the list is grouped. You can switch an on/off flag directly in the list.

!!! note "Looking for the Managed variables page?"
    The Feature Flags page replaces it. Your variables, versions, labels, and targeting rules are unchanged, and links to the old page open the same variable here. No SDK or API changes are needed.

## Creating a Flag

Click **New flag** and choose a type:

- **Toggle**: on or off, with an optional gradual rollout
- **Number**: a number with a minimum and maximum
- **String**: free-form text, or one of a list of choices
- **Config value**: a JSON value
- One of your own types, created under the **Types** tab

Then fill in:

- **Name**: a valid Python identifier (e.g., `agent_config`, `enable_new_search`)
- **Description**: optional text explaining what the flag controls
- **Initial value**: the value to serve first. To create the flag without one, turn on **Use the default in your code until you set a value**
- **Allow restricted API keys to read this flag**: turn this on for flags that browser or mobile apps read. See [External Variables and OFREP](external.md)

![New feature flag dialog](../images/variable-create-form.png)

## Changing a Flag

Click a flag to open it. The **Configure** tab controls the value your application receives and who receives it:

- For a toggle, turn the flag on or off, or move the **Gradual rollout** slider to turn it on for a share of your traffic
- For a number or a text value, edit the value in place
- For JSON config, click **Manage values**
- Under **Targeting**, click **Add rule** to serve a different value to an environment, a group, or one user, then click **Publish targeting**. To split traffic between labels, use [**Edit weights and rules**](#configuring-label-routing) instead

The other tabs show how to **use the flag** in code, its **Experiments**, its version **History**, and its **Settings**: description, aliases, visibility, JSON schema, and delete.

## Working with Values and Labels

A flag can have several labeled versions, for example `production` and `canary`. To work with them, open the **Values** panel from the **Configure** tab: click **Manage values**, or **Advanced** on a number or text value that has at most one label.

The left side shows all labels (both active and inactive), while the right panel displays the value for the selected label. Each label shows its name and what it points to (e.g., a version number, another label, or "latest").

- Select a label to view its current value
- Click the **copy** button to copy the displayed value to your clipboard
- Click **Compare** to open the full-width comparison dialog and diff the selected label against another label or saved version
- Click **Edit** to modify the value. While editing, use **Compare** (with a live `+N -M` line count) or **Revert** to review or undo unsaved changes. For **Text** variables, you can also edit the draft directly in the right pane of the comparison dialog
- Click **Save new version** to review your before-and-after diff in the comparison dialog, enter an optional change note, and create the new version assigned to the selected label
- Click **Add label** to create new labels pointing to a specific version, another label, the latest version, or the code default

In the comparison dialog, you can switch between **Split** and **Unified** views, swap sides, jump between changes, and toggle **Fold unchanged** when the diff has enough unchanged lines to collapse.

![Variable comparison dialog](../images/variable-compare.png)

**Labels** are mutable pointers to specific versions. They work like Docker tags or git branch names: you can move them to point at any version at any time.

Common label patterns:

- **`production`** / **`staging`** / **`canary`**: Environment-based labels for gradual rollouts
- **`control`** / **`treatment`**: A/B testing labels
- **`stable`** / **`experimental`**: Risk-based labels

!!! note "No labels = code default"
    If a flag serves no label and not `latest`, your application uses the code default (the `default` value passed to `logfire.var()`).

## Browsing Version History

Each flag has a **linear version history**: an append-only sequence of immutable value snapshots. Versions are numbered sequentially (1, 2, 3, ...) and once created, a version's value never changes.

The **History tab** lets you browse all saved versions:

- Each version card shows its number, creation time, author, assigned labels, and description
- Expand a version to see its full value
- Use the action buttons on each version to **edit from that version** (loads its value into the **Values** panel), **assign a label**, **copy the value**, **Compare** against another version in the full-width comparison dialog (where you can also click **Edit from vN**), or **delete** the version
- Filter versions by label using the dropdown at the top

!!! tip "Using the example value"
    When you push a variable from code using `logfire.variables_push()`, the code's default value is stored as an "example". This example appears pre-filled when you create a new version in the UI, making it easy to start from a working configuration and modify it.

## Configuring Label Routing

To split traffic across several labels, click **Edit weights and rules** on the **Configure** tab. The **Default** section controls what percentage of requests receive each labeled version. The weights are entered as percentages (0–100%) and must sum to 100% or less:

- Set `production` to `90` and `canary` to `10` for a 10% canary deployment
- Set `control` to `50` and `treatment` to `50` for a 50/50 A/B test
- To send some traffic to the newest version, set a weight for `latest`: for example, `latest` at `10` and `control` at `50` sends 10% of traffic to the newest version, 50% to the control label, and the remaining 40% falls back to the code default
- If weights sum to less than 100%, the remaining percentage uses the **code default**
- If every weight is 0%, all traffic uses the code default

Click **Publish changes** to apply the new weights.

## Targeting with Conditional Rules

The **Conditional Rules** section of **Edit weights and rules** lets you route specific users or segments to specific labels based on attributes. Rules are evaluated in order, and the first matching rule determines the routing.

To add a targeting rule:

1. Click **Add rule** in the Conditional Rules section
2. Give the rule a name and optional description
3. Add one or more conditions (all conditions must match):
    - Choose an attribute name (e.g., `plan`, `region`, `is_beta_user`)
    - Select an operator (`equals`, `does not equal`, `is in`, `is not in`, `matches regex`, etc.)
    - Enter the value to match and its type (`str`, `int`, `float`, `bool`)
4. Configure the routing percentages (by label) when this rule matches
5. Click **Publish changes**

For example, to give enterprise customers the production experience:

- Condition: `plan` equals `enterprise`
- Routing: `production` = 100%

![Weights and rules of a flag](../images/variable-detail-routing.png)

!!! important "Names must match"
    The flag name in the UI must exactly match the `name` parameter in your `logfire.var()` call. If they don't match, your application will use the code default instead of the remote configuration.
