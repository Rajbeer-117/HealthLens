# HealthLens Phase B Backend Fixes

This update addresses the failures observed in the synthetic Phase B test pack. **No templates, CSS, JavaScript, branding, layout, navigation, or UI behavior were changed.**

## Changes

- CSV reader now tolerates metadata/preamble rows with a different number of columns before the actual table header. This fixes the Fitness CSV sample that previously failed to parse and was stored only.
- Text/PDF lab extraction now retains an explicit date on each result line, allowing the same lab test to be extracted on multiple dates. Previously, only one row per lab name was retained and the report-level date was applied to all rows.
- OCR/text sleep extraction now parses dated rows and durations such as `7h24min`, `7h48min`, `6h54min`, and OCR `8hO06min`, preserving each date instead of merging them into a single total.
- Chatbot analysis now uses the full patient record, regardless of the dashboard's selected date range.
- Chatbot context now includes dated chart measurements, source-coverage details, medication/history/symptom evidence, and the model risk-score details when available.
- Simple data-list questions (glucose, LDL, BP, steps/average, sleep) are answered directly from structured chart data to prevent the LLM from incorrectly claiming measurements are absent.
- Cardiovascular risk-score questions can access the same trained-model score and factors supplied to the Summary dashboard. The answer explicitly frames it as a model screening score, not a diagnosis or absolute probability.

## Regression checks performed in this environment

- Fitness CSV: 7 days extracted; step average is 8,992.86/day.
- Multi-date PDF labs: 4 results extracted with dates retained (Aug 15 and Nov 20, 2026).
- Sleep Tracker PNG OCR: 4 dates extracted; sleep durations 7.4, 7.8, 6.9, and 8.1 hours.
- Existing bundled project sample documents: extraction counts met their expected values.
- Direct chatbot structured-answer checks: glucose dates, BP date/readings, fitness average, and sleep dates passed.

The full pytest suite could not be run in this container because Flask is not installed (`ModuleNotFoundError: flask`). Run the project tests after installing `requirements.txt` in the user's environment.
