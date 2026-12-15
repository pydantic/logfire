---
title: "Frontend"
description: "Find slow pages, browser errors, heavy resources, and user sessions from frontend telemetry in Logfire."
---
# Frontend

Use the <OpenInLogfire path="frontend" variant="inline" label="Frontend" /> page to find slow pages, browser errors, and the resources or API calls affecting real users.

The page groups browser telemetry by frontend application. A frontend application gives browser data a stable service name and a restricted token that is safe to publish in a browser bundle. The token can send data only for that application. It cannot read project data or report as another service.

!!! note "Beta"

    Frontend observability is in Beta and available to all Logfire users.

{{ video("21dbd5dbf7d61fe58d7927f9c12633ef") }}

## Send browser data

You need permission to manage frontend applications. If you do not see **Set up**, ask a project admin for access.

1. Open **Frontend** in your project and select **Set up**.
2. Create a frontend application with a stable name, such as `customer-portal`, or select an existing application.
3. Copy the generated setup, including the frontend application token and regional trace URL, into your browser application. Use the generated values, not placeholders or a regular Logfire write token.
4. Review which signals the browser SDK collects by default. See the [browser SDK guide](https://pydantic.dev/docs/logfire/instrument/typescript/packages/browser/) for automatic request tracing, Core Web Vitals, browser metrics, and framework-specific options.

Browser telemetry is sent to and stored in your Logfire project. Review the attributes your application adds before sending sensitive values.

## Find what affects users

Select a time range and, when a project has several frontend applications, choose one application or keep **All applications** selected. You can filter the results by page, domain, country, browser, operating system, or device.

The page combines several views of the same browser activity:

- **Page loads** and load-time summaries show traffic and the latency users experienced.
- **Core Web Vitals** show loading, responsiveness, and visual-stability measurements from real page loads. The default p75 view reports the 75th percentile, so 75% of observations are at or below the displayed value.
- **What's slow** identifies page elements and interactions associated with poor results.
- **Top pages** shows the most viewed routes and their load times.
- In **Requests**, sort **Resources** by **Total body size** to find the assets that account for the most bytes. Sort **API calls** by **Latency** to find slow endpoints.
- In **Errors**, use **Top errors** to see how often browser errors and failed requests occur. Open the matching records in **Live view** to investigate individual occurrences. A row can include errors with different causes. The error details show **View issue** only when Logfire matches the error to an existing issue.

When you filter to an investigation target, Logfire also shows related recorded sessions when a [session replay](session-replays.md) is available.

## Verify browser data

Load an instrumented page, interact with it, and return to **Frontend**. Expand the time range if needed. You should see a page load and the application's name.

`configureFrontend()` collects Core Web Vitals by default. Each measurement appears after the browser reports it.

## Fix missing frontend data

| Symptom | What to check |
|---------|---------------|
| **No frontend data in this range** | Confirm the generated browser setup is running, the token belongs to the selected application, and the time range includes a recent page load. |
| The application is missing | Select **All applications**, then confirm the application still exists under **Project settings → Frontend applications**. |
| Page loads appear without Core Web Vitals | Check that your browser supports the measurement. If your configuration disables Web Vitals, as the errors profile does by default, set `rum.webVitals` to `true` and reload the page. |
| Requests fail from the browser | Check the browser network panel for authentication, content-security-policy, or ad-blocker failures. |
