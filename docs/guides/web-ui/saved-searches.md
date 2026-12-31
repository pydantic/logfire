---
title: "Logfire Saved Searches: Access, Organize & Share Queries"
description: Share and access key trace queries. Logfire Saved Searches allow you to securely store and share critical log filters with your team.
---
# Saved Searches

Logfire's **Saved Searches** feature allows you to quickly access, organize, and share your most useful queries in the web UI. This feature is available on the Live page.

## 1. Opening the Search Panel

To get started, click the **Search & filter with SQL** button to open the search panel.

![Search modal trigger](../../images/guide/browser-saved-searches-trigger.png)

You'll see a panel where you can enter a query using either:

- **Direct SQL**: Write your own SQL `WHERE` clause to filter records.
- **Natural Language (AI)**: Describe your query in plain English (or another language), and Logfire will generate the SQL for you using AI. This needs **Proactive AI enabled** in your organization settings.

![Search panel](../../images/guide/browser-saved-searches-search-panel.png)

## 2. Writing and Generating Queries

- **Direct SQL**: Type your SQL directly in the editor. Autocomplete and schema hints are available.
- **Suggest an update**: With SQL in the editor, select **Suggest an update**, then describe the change you want (e.g., "only exceptions"). The AI modifies your current SQL query. Select **Explain query** for a summary of what the query does. Both options appear when AI features are enabled for your organization.
  - When your organization has turned on **Proactive AI enabled** in its settings, you can also type what you want in the editor in your own words (e.g., "all exceptions in the last hour"). Logfire suggests the SQL as you type. Press `Tab` to accept a suggestion.

![Natural language to SQL](../../images/guide/browser-saved-searches-natural-language.png)

- **Add filter…**: Use the filter pills below the editor to quickly add common filters (e.g., tags, service name, level).

## 3. Running and Reviewing Queries

- The query runs shortly after you stop typing. Select **Run query** to run it immediately.
- The results will appear in the main view, and your query will be added to the **Recent** tab for easy access.

![Recent tab](../../images/guide/browser-saved-searches-recent.png)

## 4. Saving Searches

- To save a query, select **Save search** in the editor toolbar.
- In the **Save search** dialog, enter a name for your search.
- Turn on **Private** to make the search visible only to you. By default, a saved search is visible to all project members.
- Click **Save**. Your search will now appear in the **Saved** tab.

![Save search popover](../../images/guide/browser-saved-searches-save-popover.png)

## 5. Managing Recent and Saved Searches

- **Recent**: Shows your most recently run queries. You can search by title or sort them.
- **Saved**: Shows all saved searches. You can search by title. Public searches are visible to all project members; private searches are only visible to you.
- To delete a saved search, click the three-dot menu next to it and select **Delete**.
- **Tip:** Clicking any item in the Recent or Saved list will immediately execute the corresponding query and display the results.

![Saved tab](../../images/guide/browser-saved-searches-saved.png)

## 6. Sharing and Collaboration

- Public saved searches make it easy to share useful queries with your team.
- Private searches help you keep personal or experimental queries organized.

---

## Visual Workflow

```mermaid
flowchart TD
    A["Open Project"] --> B["Click 'Search & filter with SQL'"]
    B --> C["Enter SQL Query or Describe Query in Natural Language"]
    C --> D["Optionally Use 'Add filter…' for Additional Filters"]
    D --> E["Query Runs as You Type, or Click 'Run query'"]
    E --> F["Query Appears in 'Recent' Tab"]
    F --> G["Click 'Save search' to Save Query"]
    G --> H["Name the Search and Choose Public/Private"]
    H --> I["Query Appears in 'Saved' Tab"]
    F --> J["Search or Sort Recent Queries"]
    I --> K["Search Saved Queries by Title"]
```

---

## Tips

- Use the search fields in both **Recent** and **Saved** tabs to quickly find queries by name.
- Use the **Add filter…** pills to build queries faster without writing SQL.

---

**Next Steps:**

- [Learn more about querying with SQL](explore.md)
- Learn about [dashboards](dashboards.md) and [alerts](alerts.md)
