---
title: "Frontend"
description: "Find slow pages, Core Web Vitals issues, slow API calls, heavy resources, and browser errors from real user traffic in Logfire."
---
# Frontend

Use the <OpenInLogfire path="frontend" variant="inline" label="Frontend" /> page to find slow pages, browser errors, and the resources or API calls affecting real users.

The page groups browser telemetry by frontend application. A frontend application pins a stable service name (plus an optional service namespace and environment) and issues a restricted token that is safe to publish in a browser bundle. The token can send data only for that application. It cannot read project data or report as another service.

{{ video("21dbd5dbf7d61fe58d7927f9c12633ef") }}

## Send browser data

You need permission to manage frontend applications. If you do not see **Create application** or **Set up**, ask a project admin for access.

1. Open **Frontend** in your project. If the project has no frontend application yet, select **Create application**. Otherwise select **Set up**.
2. Create a frontend application with a stable name, such as `customer-portal`, or select an existing application.
3. Install `@pydantic/logfire-browser` and copy the generated `configureFrontend()` setup, including the frontend application token and regional `baseUrl`, into your browser entry point. Use the generated values, not placeholders or a regular Logfire write token.
4. Review which signals the browser SDK collects by default. `configureFrontend()` enables automatic request and interaction tracing, uncaught error and unhandled rejection capture, and Core Web Vitals by default. See the [browser SDK guide](https://pydantic.dev/docs/logfire/instrument/typescript/packages/browser/) for framework setup, sampling, and privacy options.

Without route names, URLs with IDs such as `/projects/1` and `/projects/2` appear as separate rows. Set `rum.session.getRouteName` in `configureFrontend()` to group them under one route template. See the [route name guide](https://pydantic.dev/docs/logfire/instrument/typescript/packages/browser/#route-names).

Browser telemetry is sent to and stored in your Logfire project. Review the attributes your application adds before sending sensitive values.

To rename or delete an application, inspect its usage, or issue and revoke tokens, open the <OpenInLogfire path="frontend/applications" variant="inline" label="Frontend applications" /> page and select the application.

## Find what affects users

Select a time range and environment, and when a project has several frontend applications, choose one application or keep **All applications** selected. You can filter the page by **Domain**, **Page**, **Version**, and **Country**.

The page organizes browser activity across the tabs below and links to the underlying spans (single operations with a start time and duration) and traces (the full journey of a request) in [Live view](live.md):

- **Overview**: Summarizes **Page loads**, **p75 load**, **JS errors** (JavaScript errors), and Core Web Vitals at the 75th percentile (p75, meaning 75% of observations are at or below the displayed value). When you select one application, **Versions** compares sessions, Web Vitals, and errors across releases. Overview also shows **Main thread** blocking from Long Animation Frames and the scripts behind it, which pages, domains, countries, or scripts drag down a Core Web Vital, **Top pages**, and breakdowns by domain, country, browser, and operating system.
- **Web Vitals**: Tracks Core Web Vitals: Largest Contentful Paint (LCP), Interaction to Next Paint (INP), and Cumulative Layout Shift (CLS), alongside page-load diagnostic metrics First Contentful Paint (FCP) and Time to First Byte (TTFB). Switch between **p75**, **p90**, **p95**, and **p99**, inspect trends over time, see **What's slow** element and interaction attribution, and compare vitals per page.
- **Requests**: Splits browser network traffic into **API calls** (`fetch` and `XMLHttpRequest`) and **Resources** (scripts, stylesheets, images, and other assets). In **API calls**, review call volume, failure rate (separating server and connection failures from 4xx responses), and p75 latency, and sort by **Latency** to find slow endpoints. In **Resources**, review load counts, **Total body size**, **p75 load**, **Largest response**, and size changes across releases, and sort by **Total body size** to find the heaviest assets.
- **Errors**: Charts error trends with release markers and groups browser errors and failed requests in **Top errors**, marking errors new in a release and letting you toggle SDK-internal errors. Select a row to inspect breakdowns, the latest stack trace, and individual occurrences in [Live view](live.md). A row can include errors with different causes. The error details show **View issue** only when Logfire matches the error to an existing [issue](issues.md) (a group of the same error tracked over time).
- **Security** (Beta, Logfire Cloud only): Groups the reports that browsers send when your Content Security Policy (CSP, the rules for which scripts, images, and other resources a page can load) blocks or would block a resource. If no reports have arrived yet, the tab shows how to add reporting to your policy. Start with a report-only policy, which blocks nothing, before you enforce it. Select a violation to see its latest reports. If a violation is harmless, select **Mark as expected** to hide it by default for everyone in the project. Alerts on those reports still fire.
- **[Session replays](session-replays.md)** (Beta): Plays back recorded browser sessions next to their requests, errors, and traces. You need to add the session replay package to your application before recordings appear. **Overview** and **Errors** also show related recorded sessions when you narrow the view.

To see your original files and lines in minified JavaScript stack traces, upload your [browser source maps](../../how-to-guides/browser-source-maps.md) (Beta). When [Error Tracking](issues.md#enable-error-tracking) is on, Logfire can also group repeats of the same exception into an [issue](issues.md).

## Verify browser data

Load an instrumented page, interact with it, and return to **Frontend**. Expand the time range if needed. You should see a page load and the application's name.

`configureFrontend()` collects Core Web Vitals by default. Each measurement appears after the browser reports it.

## Fix missing frontend data

| Symptom | What to check |
|---------|---------------|
| **No frontend data in this range** | Confirm the generated browser setup is running, the token belongs to the selected application, and the time range includes a recent page load. |
| The page is empty, but the project has session replays | Select **Open session replays**, or select the **Session replays** tab. The button appears when the selected time range includes a recording. |
| The application is missing | Select **All applications**, then confirm the application still exists on the **Frontend applications** page. |
| Page loads appear without Core Web Vitals | Check that your browser supports the measurement. If your configuration disables Web Vitals, as the errors profile does by default, set `rum.webVitals` to `true` and reload the page. |
| Requests fail from the browser | Check the browser network panel for authentication, CSP, or ad-blocker failures. |
