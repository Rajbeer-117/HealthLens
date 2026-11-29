import io

import pandas as pd

from healthlens.extract import extract, read_csv, read_report_text, ocr_available


def test_long_form_csv_extracts_mixed_vitals_and_wearables():
    raw = b"Date,Patient ID,Metric,Value,Unit\n2026-11-20,HL-TEST-101,Systolic BP,136,mmHg\n2026-11-20,HL-TEST-101,Diastolic BP,84,mmHg\n2026-11-20,HL-TEST-101,Steps,8000,count\n2026-11-20,HL-TEST-101,Sleep Duration,420,minutes\n"
    ex = read_csv(raw)
    assert ex.patient_id == "HL-TEST-101"
    assert ex.sheets["Vitals Daily"].iloc[0]["Systolic BP"] == 136
    assert ex.sheets["Vitals Daily"].iloc[0]["Diastolic BP"] == 84
    assert ex.sheets["Wearable Daily"].iloc[0]["Steps"] == 8000
    assert ex.sheets["Wearable Daily"].iloc[0]["Sleep Hours"] == 7


def test_excel_header_row_after_title_is_detected():
    raw = io.BytesIO()
    with pd.ExcelWriter(raw, engine="openpyxl") as writer:
        pd.DataFrame([
            ["Home BP Export", None, None, None],
            ["Patient ID", "Date", "Systolic (mmHg)", "Diastolic (mmHg)"],
            ["HL-TEST-101", "2026-11-20", 136, 84],
            ["HL-TEST-101", "2026-11-21", 132, 82],
        ]).to_excel(writer, sheet_name="Measurements", index=False, header=False)
    ex = extract("home_bp.xlsx", raw.getvalue())
    assert ex.patient_id == "HL-TEST-101"
    assert len(ex.sheets["Vitals Daily"]) == 2
    assert list(ex.sheets["Vitals Daily"]["Systolic BP"]) == [136, 132]


def test_medical_summary_text_extracts_medications_history_and_notes():
    text = """Patient Name: Maya Patel
Patient ID: HL-TEST-101
Medical History:
- Hypertension diagnosed 2021-02-10
- Prior surgery 2019-04-03
Medications:
- Aspirin 81 mg daily
- Atorvastatin 20 mg nightly
Medical Summary:
Patient reports stable health and no recent symptoms.
"""
    ex = read_report_text(text)
    assert len(ex.sheets["Medical History"]) == 2
    assert len(ex.sheets["Medication History"]) == 2
    assert "stable health" in ex.sheets["Encounters & Notes"].iloc[0]["Clinical Note"]
    assert ex.readings >= 5


def test_all_project_sample_documents_still_extract():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "sample_documents"
    expected = {
        "01_lab_report_2025-09-25.pdf": 15,
        "02_lab_report_2026-01-22.docx": 13,
        "03_home_blood_pressure_monitor.csv": 365,
        "04_fitness_tracker_export.csv": 365,
        "05_period_tracker.csv": 10,
        "06_lab_report_photo_2026-04-18.png": 14 if ocr_available() else 0,
        "07_clinic_visit_2026-04-18.txt": 1,
        "08_lab_results_2026-01-08.csv": 13,
    }
    for filename, count in expected.items():
        ex = extract(filename, (root / filename).read_bytes())
        assert ex.readings >= count, (filename, ex.note, ex.readings)


def test_long_form_lab_csv_extracts_canonical_names_and_units():
    raw = b"Date,Patient ID,Test Name,Result,Unit,Reference Range\n2026-11-20,HL-TEST-101,HbA1c,5.2,%,4.0-5.6\n2026-11-20,HL-TEST-101,LDL-C,112,mg/dL,<100\n"
    ex = read_csv(raw)
    assert ex.patient_id == "HL-TEST-101"
    assert list(ex.sheets["Lab Results"]["Test Name"]) == ["HbA1c", "LDL cholesterol"]
    assert list(ex.sheets["Lab Results"]["Result"]) == [5.2, 112]


def test_docx_table_medication_header_is_parsed():
    import pytest
    Document = pytest.importorskip("docx").Document
    raw = io.BytesIO()
    doc = Document()
    doc.add_paragraph("Patient Name: Maya Patel")
    doc.add_paragraph("Patient ID: HL-TEST-101")
    doc.add_paragraph("Medications:")
    table = doc.add_table(rows=1, cols=3)
    table.rows[0].cells[0].text = "Medication"
    table.rows[0].cells[1].text = "Dose"
    table.rows[0].cells[2].text = "Frequency"
    cells = table.add_row().cells
    cells[0].text = "Aspirin"
    cells[1].text = "81 mg"
    cells[2].text = "daily"
    doc.save(raw)
    ex = extract("medical_summary.docx", raw.getvalue())
    assert len(ex.sheets["Medication History"]) == 1
    med = ex.sheets["Medication History"].iloc[0]
    assert med["Medication"] == "Aspirin" and med["Dose"] == "81 mg" and med["Frequency"] == "daily"


def test_csv_metadata_preamble_does_not_break_wide_fitness_export():
    raw = b"SYNTHETIC TEST DATA\nPatient Name,Maya Patel\nPatient ID,HL-TEST-101\nSex,Female\nDOB,1988-04-22\nDate,Steps,Active_Minutes,Resting_Heart_Rate,Sleep_Hours\n2026-11-17,8200,42,68,7.4\n2026-11-18,10450,56,66,7.8\n"
    ex = read_csv(raw)
    wearable = ex.sheets["Wearable Daily"]
    assert len(wearable) == 2
    assert list(wearable["Steps"]) == [8200, 10450]
    assert list(wearable["Active Minutes"]) == [42, 56]
    assert list(wearable["Resting HR"]) == [68, 66]
    assert list(wearable["Sleep Hours"]) == [7.4, 7.8]


def test_text_lab_report_preserves_multiple_dates_for_same_test():
    text = """Patient Name: Maya Patel
Patient ID: HL-TEST-101
Date Test Result Unit
2026-08-15 Fasting Glucose 102 mg/dL
2026-11-20 Fasting Glucose 96 mg/dL
2026-08-15 LDL Cholesterol 128 mg/dL
2026-11-20 LDL Cholesterol 112 mg/dL
"""
    ex = read_report_text(text)
    labs = ex.sheets["Lab Results"]
    assert len(labs) == 4
    assert list(labs["Date"].dt.strftime("%Y-%m-%d")) == ["2026-08-15", "2026-11-20", "2026-08-15", "2026-11-20"]


def test_sleep_tracker_ocr_preserves_daily_sleep_dates():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    test_pack = root.parent / "HealthLens_PhaseB_TestPack"
    image = test_pack / "06_SLEEP_TRACKER_PNG.png"
    if not image.exists() or not ocr_available():
        return
    ex = extract(image.name, image.read_bytes())
    wearable = ex.sheets["Wearable Daily"]
    assert len(wearable) == 4
    assert list(wearable["Sleep Hours"]) == [7.4, 7.8, 6.9, 8.1]


def test_chatbot_structured_measurement_answers_use_chart_points():
    from healthlens.llm import structured_answer
    analysis = {
        "charts": {
            "glucose": {"label": "Fasting glucose", "unit": "mg/dL", "points": [
                {"date": "2026-08-15", "value": 102}, {"date": "2026-11-20", "value": 96}]},
            "ldl": {"label": "LDL cholesterol", "unit": "mg/dL", "points": [
                {"date": "2026-08-15", "value": 128}, {"date": "2026-11-20", "value": 112}]},
            "sbp": {"points": [{"date": "2026-11-17", "value": 124}]},
            "dbp": {"points": [{"date": "2026-11-17", "value": 79}]},
            "steps": {"label": "Steps", "unit": "steps", "points": [
                {"date": "2026-11-17", "value": 8200}, {"date": "2026-11-18", "value": 10450}]},
            "sleep": {"label": "Sleep", "unit": "hours", "points": [
                {"date": "2026-11-17", "value": 7.4}, {"date": "2026-11-18", "value": 7.8}]},
        }
    }
    assert "2026-08-15: 102" in structured_answer(analysis, "List all my fasting glucose results with dates")['answer']
    assert "2026-11-20: 112" in structured_answer(analysis, "List all LDL results with dates")['answer']
    assert "2026-11-17: 124/79" in structured_answer(analysis, "List BP readings by date")['answer']
    assert "2 days" in structured_answer(analysis, "How many days of fitness data and average steps?")['answer']
    assert "2026-11-18: 7.8" in structured_answer(analysis, "List sleep measurements with dates")['answer']


def test_chatbot_risk_score_explanation_uses_score_inputs():
    from healthlens.llm import structured_answer
    analysis = {"charts": {}, "risk_scores": {"cardiovascular": {
        "score": 100, "level": "High", "sources_used": ["labs", "vitals"],
        "raising": [{"name": "LDL", "detail": "latest LDL 112"}],
        "lowering": [{"name": "Age", "detail": "age 38"}],
    }}}
    answer = structured_answer(analysis, "Why is my cardiovascular risk score 100 out of 100?")['answer']
    assert "100/100" in answer and "LDL" in answer and "labs, vitals" in answer


def test_medication_table_filters_vitals_headers_and_fragments():
    from healthlens.extract import table_to_sheets
    df = pd.DataFrame({
        'Medication': ['Cetirizine', 'Vitals', 'Date Blood Pressure Pulse Weight', '/76 70 64.0 kg', 'Medication'],
        'Dose': ['10 mg', None, None, None, None],
        'Frequency': ['PRN', None, None, None, None],
    })
    sheets = table_to_sheets(df)
    meds = sheets.get('Medication History')
    assert meds is not None
    assert list(meds['Medication']) == ['Cetirizine']
    assert meds.iloc[0]['Dose'] == '10 mg'


def test_chatbot_answers_medication_questions_even_when_none_are_recorded():
    from healthlens.llm import question_is_record_related, structured_answer
    analysis = {"charts": {}, "evidence": [], "medication_context": [], "data_quality": {}}
    question = "Which medications are recorded in my file?"
    assert question_is_record_related(analysis, question)
    assert "No medication names" in structured_answer(analysis, question)["answer"]
    recorded = {"charts": {}, "evidence": [], "medication_context": [
        {"medication": "Metformin", "metric": "adherence", "after": 82.0, "evidence": "E1"}
    ], "data_quality": {}}
    assert "Metformin" in structured_answer(recorded, question)["answer"]


def test_chatbot_lists_missing_measurements_from_partial_sources():
    from healthlens.llm import question_is_record_related, structured_answer
    analysis = {"charts": {}, "evidence": [], "data_quality": {"sources": [
        {"source": "Vitals Daily", "status": "partial", "detail": "Blank values: Blood pressure"},
        {"source": "Wearable Daily", "status": "partial", "detail": "Blank values: Sleep hours"},
    ]}}
    question = "What important health measurements are missing?"
    assert question_is_record_related(analysis, question)
    answer = structured_answer(analysis, question)["answer"]
    assert "Vitals Daily" in answer and "Wearable Daily" in answer


def test_chatbot_compares_sleep_and_blood_pressure_in_one_answer():
    from healthlens.llm import structured_answer
    analysis = {"charts": {
        "sleep": {"points": [
            {"date": "2026-01-01", "value": 7.2},
            {"date": "2026-01-02", "value": 7.8},
            {"date": "2026-01-03", "value": 6.9},
        ]},
        "sbp": {"points": [
            {"date": "2026-01-01", "value": 120},
            {"date": "2026-01-02", "value": 128},
            {"date": "2026-01-03", "value": 124},
        ]},
        "dbp": {"points": [
            {"date": "2026-01-01", "value": 78},
            {"date": "2026-01-02", "value": 82},
            {"date": "2026-01-03", "value": 80},
        ]},
    }, "evidence": []}
    answer = structured_answer(analysis, "Compare my sleep with my blood pressure.")["answer"]
    assert "average blood pressure" in answer and "average sleep" in answer
    assert "relationship" in answer or "association" in answer
