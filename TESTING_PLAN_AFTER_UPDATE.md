# HealthLens testing sequence after the update

Use the test files in the synthetic reports bundles. Test in this order and report the actual result/screenshots for failures.

## 1. Patient identity safety (critical)
1. Upload a report whose Patient ID matches the active record: accepted.
2. Upload another patient's report with a different Patient ID: must be rejected; no values or document added.
3. Upload a different ID but matching name/DOB: still rejected (strict ID policy).
4. Upload a report with a conflicting name, sex, or DOB: rejected.
5. Upload a file with no Patient ID: allowed only if no other identity conflict; device exports may omit IDs.
6. Upload CSV/text/workbook containing multiple distinct Patient IDs: rejected before storage.
7. Upload the same file twice: duplicate warning, no double count.

## 2. Extraction
8. Upload a lab image (JPG/PNG): inspect extracted count and report summary; verify all extracted rows in the extraction review table.
9. Upload text-based lab PDF: extract lab names, values, units and dates.
10. Upload scanned PDF: OCR should extract text if Tesseract and PyMuPDF are installed.
11. Upload BP log PDF/text: every dated BP row and pulse should be extracted.
12. Upload fitness tracker CSV/image/text: steps, active minutes, sleep and resting HR should be recognized where labels/values are supported.
13. Upload period tracker CSV/PDF/text: cycle start, cycle length, bleed days and symptoms should be extracted.
14. Upload a non-health or blank document: stored only with an understandable reason.

## 3. Dates and summary
15. Report with DOB but no test date: values extracted, dates left unknown; DOB must not appear as a measurement date.
16. Report with a separate report/test date: extracted values use that date.
17. Upload old report today: trend should use its test date, not upload date.
18. Individual document View: check Patient ID and all extracted rows.
19. Overall summary: check latest values, flags, trends and missing-data indicators.

## 4. Record integrity
20. Upload multiple documents for one patient: combine without duplicates.
21. Delete one document: its contributed values disappear and summary recalculates.
22. Delete the latest report: older report becomes latest where applicable.
23. Logout/login and refresh: record remains.
24. Use a second account: no access to the first account's records or chatbot data.

## Known note
Existing uploaded documents are not automatically re-extracted after this code update. Delete a test document and upload it again to exercise the new parser.
