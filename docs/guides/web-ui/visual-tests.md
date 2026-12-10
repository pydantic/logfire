---
title: Review screenshot changes before you merge
description: Set up Logfire Visual Tests for a GitHub repository and review screenshot changes against a baseline.
---

# Visual Tests

See what a pull request changes on screen before you merge it. Visual Tests compares the screenshots your test suite captures in GitHub Actions with a **baseline**, the reference screenshots for the branch. Logfire matches screenshots by name and highlights the pixels that changed so you can spot a regression or approve an intentional change.

!!! note "Experimental"
    Visual Tests is experimental and access is limited. [Contact Pydantic](https://pydantic.dev/contact) to request access.

## Set up a repository

After Pydantic grants access, open **Visual tests** in your Logfire project sidebar and select **Add repository** or **Setup**. The setup dialog provides an upload step for your project's API URL.

1. With Node.js 20.19 or later, install the uploader in the repository that captures the screenshots. Commit your lockfile and install dependencies in GitHub Actions with `npm ci`.

    ```bash
    npm install --save-dev @pydantic/comparoscope-sdk
    ```

2. In **Project → Settings → Write tokens**, create a dedicated [write token](../../how-to-guides/create-write-tokens.md) for this repository. Set an expiration date and save the token as the repository's `COMPAROSCOPE_TOKEN` GitHub Actions secret.
3. Copy the upload step from **Setup** into your workflow after your screenshot tests. Set `--dir` to the directory that contains your Portable Network Graphics (PNG) files and `--name` to a suite name that no other repository in this Logfire project uses. Keep screenshot names stable across runs.
4. Run the workflow on your default branch to establish a baseline. Then run it on a pull request that makes a visible change. Use the same suite name in both runs.

!!! warning "Use trusted workflows and test data"
    The upload step sends the screenshot images to Logfire. Use test accounts and sample data so the images contain no secrets or customer information. Keep the write token in trusted jobs. Keep it out of jobs that run code from untrusted pull requests, including `pull_request_target` jobs that check out that code.

### Verify the upload

Open **Visual tests → Repositories**. The repository appears after its first upload. Search by repository name, switch between tiles and a list, or filter for **Needs review**. To enroll another repository, select **Add repository**.

<img src="../../images/visual-tests/repositories.png" alt="Three example repositories in tile view, with the storefront repository marked Needs review." width="1207" height="393" loading="lazy" />

## Review a pull request

Open the build from **Builds** or from the repository's pull request list. The linked pull request number opens GitHub.

Select a changed screenshot to see the **Baseline** and **This build** side by side. In this checkout example, the button label changes from **Checkout** to **Place order** and its background turns dark. **Changes** highlights the affected area.

<img src="../../images/visual-tests/review.png" alt="Side-by-side checkout screenshots with the changed Place order button outlined in magenta and review controls above the comparison." width="1311" height="635" loading="lazy" />

Approve an intended change to use that screenshot as the branch's new baseline. Reject a regression to keep the prior baseline. If the pull request closes or merges while the build still needs review, the list shows **Not reviewed**.

To post a review check in GitHub, connect the **Visual tests** GitHub App in your Logfire organization settings, then select the repository in **Visual tests** settings. Each project can post checks to one repository.

## Track activity across repositories

Open **Overview** and use the time picker to choose a range. The build and screenshot totals, **Screenshots reviewed**, activity chart, and recent builds use that range. **Enrolled repositories** counts repositories that have retained builds across all dates. **Screenshots reviewed** counts approvals and rejections in the selected builds.

<img src="../../images/visual-tests/overview.png" alt="Visual Tests Overview with the Last 30 days picker, four activity totals, and the Screenshots over time chart." width="2880" height="1204" loading="lazy" />

## Troubleshooting

- **Visual tests is missing from the sidebar.** Ask Pydantic for access and confirm which Logfire project to use.
- **The repository is missing after a run.** Check the upload step's GitHub Actions log. Verify the workflow reached that step, the directory contains PNG files, and the write token belongs to the project you opened.
- **A screenshot shows as new on every run.** Confirm the default-branch build completed and that both builds use the same suite name and screenshot name.
