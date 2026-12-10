---
title: "Find expensive code with profiling"
description: "Find a spike in sampled work, follow expensive call paths in a flamegraph, and identify the functions that account for the most work."
---
# Profiling

Find which parts of your code use the most processor time. Profiles show the functions your application was running when the profiler took a sample. Use them to investigate a spike in CPU usage or find the code that does the most work during a busy period.

!!! note "Experimental"

    Profiling is experimental and available by request. [Contact Pydantic support](mailto:support@pydantic.dev) for access and help connecting a profiler.

## Before you start

Your project needs a profiler that sends [OpenTelemetry profiles](https://opentelemetry.io/docs/concepts/signals/profiles/). Each sample records a **call stack**, the sequence of function calls active on a thread when the profiler observed it. For example, a stack can show a checkout request calling a pricing function and then a tax calculation.

The profile types you see depend on what your profiler sends. **Processor time** helps you find code that uses the CPU. **Wall time**, shown in the examples below, measures elapsed time and can include time spent waiting.

## Find a time window and service

1. Open **Explore → Profiles** from your project's sidebar. Start with **Overview** and choose a time range.
2. Check the **Sample timeline**. It combines samples across services for the profile type shown. Drag across a spike or choose **Inspect peak** to narrow the time range.
3. Under **Services sending profiles**, choose **Flamegraph** next to the service you want to investigate.

In this example, `checkout-api` and `catalog-worker` both report wall-time samples. `checkout-api` has the most samples in the selected range.

![Profiles Overview with a project-wide sample timeline and two profiled services](../../images/profiling/overview.webp)

Select **Compare** to show the preceding window of the same length as a dashed line.

## Follow an expensive call path

A **flamegraph** groups samples that share the same call path. Each rectangle is a function, or **frame**. Wider frames account for more of the selected measure. In **Call tree**, the rows below a frame show the functions it called. Read the width as a share of the profile. Use the timeline to see when the work happened.

- Select a frame to inspect it. Double-click the frame to zoom into its call path, or use **Fit view** to zoom back out.
- Use **Find a frame** if you know a function's name. In the frame details, select **Show all callers** to see the different paths that reached it.
- Use **Heaviest leaves** to start with the functions where samples ended. Use **Frames** to filter the types of frames you see.

In the checkout example, the selected `eligible_discount` frame accounts for about 69% of sampled wall time. Its **Self** and **Inclusive** values are both 4.32 seconds, so the samples for that call path ended in `eligible_discount`.

![Flamegraph for a checkout service with a selected function and its sampled values in the inspector](../../images/profiling/flamegraph.webp)

## Find the functions doing the work

Open **Functions** to see a ranked list for the selected service. **Self** counts work sampled inside the function itself. **Total** also includes work sampled inside the functions it calls. Sort by **Self** to find where to start optimizing. Sort by **Total** to find functions whose calls to other functions account for significant work. Shares based on total can overlap because a sample can count toward both a function and its callers.

Choose a function to find it in the flamegraph, or use **Show callers** in its row actions to see how the application reached it.

![Functions tab ranking functions by self value and showing each function's total and share of the profile](../../images/profiling/functions.webp)

## Troubleshoot a profile

- **A service is missing.** Confirm its profiler is sending samples to this project. Widen the time range or check the environment filter. Service names come from the profiler's `service.name` attribute.
- **Frames show addresses.** Open **Profile details** to see how many loaded frames lack names. Select an address to inspect its executable information. Ask Pydantic support about supplying debug symbols for the build you profiled.
- **The profile is partial or slow to load.** Choose a shorter time range around the activity you want to inspect.
