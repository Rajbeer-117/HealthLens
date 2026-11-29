# HealthLens Phase B fixes

## Changes made
- Document deletion now removes the document's extracted facts before deleting the document metadata and invalidates all cached analyses for the signed-in user. This forces dashboard, summary, and chatbot data to rebuild from the remaining uploads.
- Medication extraction filters common table headers, section labels, and vital-sign fragments so they are not displayed as medications. Text-based medication parsing applies the same safeguards and recognizes PRN / as-needed frequency.
- Removed the duplicate **Your details / Who this record belongs to** profile card. The existing Account and Patient Details sections remain.
- Added a regression test for medication-table noise filtering.

## Validation
- `py_compile` passed for `app.py` and `healthlens/extract.py`.
- Direct extraction check passed: only Cetirizine is retained from a table containing Vitals/header/numeric fragments.
- The pytest suite could not run in this environment because Flask is not installed (`ModuleNotFoundError: flask`). Run the full test suite in the project's virtual environment after installing requirements.

## Retest after installing
1. Upload the sleep tracker, verify the sleep trend.
2. Delete that document and refresh Summary. Measurements sourced only from it should disappear. If sleep remains, verify whether another upload also contains sleep values.
3. Open Profile: only valid medications should appear; the duplicate Your Details card should be absent.
4. Test chatbot questions against the remaining uploaded documents.

## Phase C additions

- Risk scoring now requires at least one actual measurement relevant to a category. Demographics and missingness flags alone do not create a patient-specific score.
- Each emitted score reports the number of available category measures, the expected measure count, a completeness percentage, missing measures, and an explicit educational/non-diagnostic note. Partial single-document uploads remain eligible when they contain relevant measurements.
- The observations API groups identical measurements repeated across multiple uploaded documents and returns the contributing source filenames together. Different values on the same date are retained.
- Added regression tests for lab-only scoring, BP-only scoring, no-measurement suppression, cross-upload duplicate merging, and preservation of distinct same-day results.
