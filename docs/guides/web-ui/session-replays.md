---
title: "Session Replay"
description: "Replay a user's browser session alongside navigation, network, console, and Logfire trace data."
---
# Session Replay

Use <OpenInLogfire path="frontend/session-replays" variant="inline" label="Session replays" /> to reproduce what a user saw, then connect the recording to browser errors, failed requests, and the matching Logfire spans.

A session replay records changes to the page's document structure and user interactions. Logfire reconstructs those events in a player. It does not store a video stream.

You'll find recordings in the **Session replays** tab of the [Frontend](frontend.md) page. Open **Frontend** in the project sidebar, then select the tab.

!!! note "Beta"

    Session Replay is in beta and available on every plan. Its features and settings can change between releases.

{{ video("e49bf181d6a087689147e170f104b86a") }}

## Record sessions

1. In the project sidebar, open **Frontend**. If you see an introduction instead of the tabs, select **Skip for now**.
2. Select the **Session replays** tab. If the tab shows an introduction, select **Set up session replay**. Otherwise select **Create application** if the project has no frontend application yet, or **Set up** to use an existing one.
3. Copy the generated browser setup, including the frontend application token and regional trace URL, into your application. Use the generated values, not placeholders or a regular Logfire write token.
4. Install the optional `@pydantic/logfire-session-replay` package.
5. Follow the [Session Replay setup](https://pydantic.dev/docs/logfire/instrument/typescript/packages/browser/#session-replay) to load the recorder and configure the replay endpoint.
6. Deploy the change, open the application, and interact with more than one page or control.

Replay data is sent to and stored in your Logfire project. The recorder masks rendered text, input values, and images by default, and removes query strings and fragments from captured URLs. The recorder leaves console capture off by default, but the setup that Logfire generates sets `captureConsole: true`, so recordings include console output. Remove that option to keep console output out of recordings. Those defaults do not redact document attributes, CSS-generated content, resource URLs, or custom-event payloads. Review the [privacy controls](https://pydantic.dev/docs/logfire/instrument/typescript/packages/browser/#session-replay) before recording pages that contain sensitive data.

## Find a useful recording

The list shows the entry page, user identity when available, last page, activity counts, duration, and start time. Use the time range, duration, error-only, and text filters to narrow the list. The search matches users, pages, and session identifiers.

Open a recording to inspect:

- **Playback**, including idle-period skipping and activity markers.
- **Activity**, such as navigation, clicks, and input activity.
- **Network**, including failed and incomplete requests.
- **Console**, when the application explicitly enables console capture.
- **Session and browser context**, including URLs, environment, application version, country, language, and platform when those values were retained.
- **Browser telemetry**, with a link to every span from the same browser session in Live view.

The event rows are synchronized with playback. Select an activity, network request, or console entry to seek to that point in the recording.

## Verify a recording

After using the instrumented application, open **Frontend → Session replays** and include the session's start time in the selected range. You should see the entry page and activity counts. Open the row and confirm that playback and the activity list advance together.

## Fix missing or incomplete recordings

| Symptom | What to check |
|---------|---------------|
| **No replays in this time range** | Expand the time range. If the list is still empty, confirm the optional replay package loads, the replay endpoint accepts the frontend application token, and the browser did not block the request. |
| A recording stops early | Some replay chunks failed to upload or download. Check browser network failures and retry from the replay page. |
| The recording is playable but browser telemetry is empty | Confirm browser spans and replay chunks share the same application setup and browser session. Also check the organization's retention period and the sampling configuration. Logfire keeps a recording for 30 days, whatever the retention period is. |
| Text or images are missing from playback | Text, input, and image masking is on by default, and a masked image plays back as a gray placeholder. Change masking only after reviewing what the page may expose. |
