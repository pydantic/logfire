---
name: review-integration
description: "Review a PR which adds an integration/instrumentation. Only use when invoked explicitly."
---

Don't use this skill implicitly when asked to review an integration. In that case, just read dev-docs/integration-guidelines.md.
Do all this in a separate worktree.
Place supporting repository checkouts, including those used for documentation previews, in sibling directories outside the reviewed checkout so test discovery does not collect their tests.
First, make obvious fixes to the original PR: fix failing CI and fix merge conflicts.
Read dev-docs/integration-guidelines.md in the root of the repo.
Systematically ensure that every item on the list is checked.
Create a new PR stacked on top of the PR under review to fix any missing items.
Fix anything that is obviously wrong, such as failing tests.
If CI doesn't run in the PR because it's in a fork, run the full test suite locally, ensure 100% coverage as CI would, and ensure linting, formatting, and type checking pass. Commit any fixes to the new PR.
Add an inline comment to a file in the new PR for each remaining issue not addressed that needs maintainer input, whether it relates to the checklist or just anything else you notice. The comment should start with "(AI) ".
For a stacked PR, merge main into its base branch as well, then merge the updated base into the review branch. Push both branches and verify the GitHub diff contains only the intended review changes.
When either PR is being reviewed, include any requested integration-guideline additions directly in that PR.
