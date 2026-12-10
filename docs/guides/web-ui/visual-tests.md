---
title: See what a pull request changes with Visual Tests
description: See which screens a code change affects, compare screenshots side by side in Logfire, and review the changes before you merge.
---

# Visual Tests

See which parts of your app look different before you merge a pull request. As coding agents help teams ship more changes each day, it gets harder to see how far any one change reaches. A small edit to a shared button can affect several screens. Whether a person or an agent wrote the change, reviewers need to see what users will see.

Visual Tests compares screenshots from GitHub Actions with a **baseline**, the reference screenshots for the branch. It matches screenshots by name and highlights changed pixels. You can see which of the screens your tests cover changed, then decide whether each change belongs in the release.

!!! note "Experimental"
    Visual Tests is experimental and access is limited. [Contact Pydantic](https://pydantic.dev/contact) to request access.

## See what changed in checkout

Suppose a coding agent opens a pull request to rename the checkout button from **Checkout** to **Place order**. The screenshot list shows changes on desktop and mobile. Select `checkout/desktop` to see **Baseline** and **This build** side by side. The magenta outline draws your eye to the button, which also has a darker background. Now you can check whether that style change was intended.

<img src="../../images/visual-tests/review.png" alt="Logfire flags changes in both desktop and mobile checkout. The desktop comparison shows the light Checkout button beside the dark Place order button, with the difference outlined in magenta." width="1311" height="635" loading="lazy" />

Use **Changed** to work through the screenshots affected by the pull request. Approve an intentional change to make that screenshot the branch's new baseline. Reject a regression to keep the previous baseline.

## Run your first comparison

After Pydantic grants access, open **Visual tests** in your Logfire project sidebar and select **Setup**. The dialog provides the GitHub Actions upload step for your project.

1. With Node.js 20.19 or later, install the uploader in the repository that captures the screenshots. Commit your lockfile and install dependencies in GitHub Actions with `npm ci`.

    ```bash
    npm install --save-dev @pydantic/comparoscope-sdk
    ```

2. In **Project → Settings → Write tokens**, create a dedicated [write token](../../how-to-guides/create-write-tokens.md) for this repository. Set an expiration date and save the token as the repository's `COMPAROSCOPE_TOKEN` GitHub Actions secret.
3. Copy the upload step from **Setup** into your workflow after your screenshot tests. Set `--dir` to the directory that contains your Portable Network Graphics (PNG) files and `--name` to a suite name that no other repository in this Logfire project uses. Keep screenshot names stable across runs.
4. Run the workflow on your default branch to establish a baseline. Then run it on a pull request from the same repository that makes a visible change. Use the same suite name in both runs.

!!! warning "Use trusted workflows and test data"
    The upload step sends screenshot images to Logfire. Capture test accounts and sample data so the images contain no secrets or customer information. Keep the write token out of jobs that run untrusted pull request code, including `pull_request_target` jobs that check out that code.

### Verify the comparison

Open **Visual tests → Builds** and choose the build for your pull request. A build with changes awaiting a decision shows **Needs review**. Select a changed screenshot to compare it with the baseline.

## Troubleshooting

- **Visual tests is missing from the sidebar.** Ask Pydantic for access and confirm which Logfire project to use.
- **The build is missing after a run.** Check the upload step's GitHub Actions log. Verify the workflow reached that step, the directory contains PNG files, and the write token belongs to the project you opened.
- **A screenshot shows as new on every run.** Confirm the default-branch build completed and that both builds use the same suite name and screenshot name.
