---
title: "Frontend"
description: "Find slow pages, Core Web Vitals issues, slow API calls, heavy resources, and browser errors from real user traffic in Logfire."
---
# Frontend

Use the <OpenInLogfire path="frontend" variant="inline" label="Frontend" /> page to find slow pages, browser errors, and the resources or API calls affecting real users.

The page groups browser telemetry by frontend application. A frontend application pins a stable service name (plus an optional service namespace and environment) and issues a restricted token that is safe to publish in a browser bundle. The token can send data only for that application. It cannot read project data or report as another service.

{{ video("21dbd5dbf7d61fe58d7927f9c12633ef") }}

## Send browser data

You need permission to manage frontend applications. If you do not see **Set up**, ask a project admin for access.

1. Open **Frontend** in your project and select **Set up** (or open **Project settings → Frontend applications**).
2. Create a frontend application with a stable name, such as `customer-portal`, or select an existing application.
3. Install `@pydantic/logfire-browser` and copy the generated `configureFrontend()` setup, including the frontend application token and regional `baseUrl`, into your browser entry point. Use the generated values, not placeholders or a regular Logfire write token.
4. Review which signals the browser SDK collects by default. `configureFrontend()` enables automatic request and interaction tracing, uncaught error and unhandled rejection capture, and Core Web Vitals by default. See the [browser SDK guide](https://pydantic.dev/docs/logfire/instrument/typescript/packages/browser/) for framework setup, sampling, and privacy options.

Without route names, URLs with IDs such as `/projects/1` and `/projects/2` appear as separate rows. Set `rum.session.getRouteName` in `configureFrontend()` to group them under one route template. See the [route name guide](https://pydantic.dev/docs/logfire/instrument/typescript/packages/browser/#route-names).

Browser telemetry is sent to and stored in your Logfire project. Review the attributes your application adds before sending sensitive values.

To rename or delete an application, inspect its usage, or issue and revoke tokens, open **Project settings → Frontend applications**.

## Find what affects users

Select a time range and environment, and when a project has several frontend applications, choose one application or keep **All applications** selected. You can filter the page by **Domain**, **Page**, **Version**, and **Country**.

The page organizes browser activity across five default tabs (with an optional **Security** tab available through Early access) and links to the underlying spans (single operations with a start time and duration) and traces (the full journey of a request) in [Live view](live.md):

- **Overview**: Summarizes **Page loads**, **p75 load**, **JS errors** (JavaScript errors), and Core Web Vitals at the 75th percentile (p75, meaning 75% of observations are at or below the displayed value). When you select one application, **Versions** compares sessions, Web Vitals, and errors across releases. Overview also shows **Main thread** blocking from Long Animation Frames and the scripts behind it, which pages, domains, countries, or scripts drag down a Core Web Vital, **Top pages**, and breakdowns by domain, country, browser, and operating system.
- **Web Vitals**: Tracks Core Web Vitals: Largest Contentful Paint (LCP), Interaction to Next Paint (INP), and Cumulative Layout Shift (CLS), alongside page-load diagnostic metrics First Contentful Paint (FCP) and Time to First Byte (TTFB). Switch between **p75**, **p90**, **p95**, and **p99**, inspect trends over time, see **What's slow** element and interaction attribution, and compare vitals per page.
- **Requests**: Splits browser network traffic into **API calls** (`fetch` and `XMLHttpRequest`) and **Resources** (scripts, stylesheets, images, and other assets). In **API calls**, review call volume, failure rate (separating server and connection failures from 4xx responses), and p75 latency, and sort by **Latency** to find slow endpoints. In **Resources**, review load counts, **Total body size**, **p75 load**, **Largest response**, and size changes across releases, and sort by **Total body size** to find the heaviest assets.
- **Errors**: Charts error trends with release markers and groups browser errors and failed requests in **Top errors**, marking errors new in a release and letting you toggle SDK-internal errors. Select a row to inspect breakdowns, the latest stack trace, and individual occurrences in [Live view](live.md). A row can include errors with different causes. The error details show **View issue** only when Logfire matches the error to an existing [issue](issues.md) (a group of the same error tracked over time).
- **[Session replays](session-replays.md)** (Beta): Plays back recorded browser sessions next to their requests, errors, and traces. You need to add the session replay package to your application before recordings appear. **Overview** and **Errors** also show related recorded sessions when you narrow the view.

## Early access features

Some frontend capabilities are in early access and require an opt-in under **Settings → Early access** (available when your account belongs to an eligible organization or on self-hosted deployments; choices apply to your account in that browser):

- **Content Security Policy (CSP) violations** (Early access, Logfire Cloud only): Adds the **Security** tab to inspect browser CSP violation reports and configure report-only or enforced reporting headers. Enable **Frontend Content Security Policy violations** in Early access.
- **[Browser source maps](../../how-to-guides/browser-source-maps.md)** (Early access): Resolves minified JavaScript stack traces back to original source files and lines when Logfire receives the exception, so a resolved exception can group into an [issue](issues.md). Enable **Browser source maps** under **Observability** in **Settings → Early access**.

## Verify browser data

Load an instrumented page, interact with it, and return to **Frontend**. Expand the time range if needed. You should see a page load and the application's name.

`configureFrontend()` collects Core Web Vitals by default. Each measurement appears after the browser reports it.

## Fix missing frontend data

| Symptom | What to check |
|---------|---------------|
| **No frontend data in this range** | Confirm the generated browser setup is running, the token belongs to the selected application, and the time range includes a recent page load. |
| The application is missing | Select **All applications**, then confirm the application still exists under **Project settings → Frontend applications**. |
| Page loads appear without Core Web Vitals | Check that your browser supports the measurement. If your configuration disables Web Vitals, as the errors profile does by default, set `rum.webVitals` to `true` and reload the page. |
| Requests fail from the browser | Check the browser network panel for authentication, CSP, or ad-blocker failures. |
