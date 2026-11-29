"""Phase C regression tests: partial uploads, per-category evidence, and repeat-safe observations."""
import pandas as pd

from healthlens import risk_model
from healthlens.data import merge_workbooks
from healthlens.extract import read_csv


def test_one_lab_document_can_score_only_categories_with_lab_evidence():
    ex = read_csv(b"Date,Patient ID,Test Name,Result,Unit,Reference Range\n"
                  b"2026-11-20,HL-TEST-101,Fasting glucose,106,mg/dL,70-99\n"
                  b"2026-11-20,HL-TEST-101,LDL-C,128,mg/dL,<100\n")
    scores = risk_model.score(ex.sheets)
    assert 'metabolic' in scores
    assert 'cardiovascular' in scores
    assert 'pcos' not in scores  # no female identity/cycle evidence in this single lab report
    assert scores['metabolic']['sources_used'] == ['labs']
    assert scores['metabolic']['inputs_available'] > 0
    assert scores['metabolic']['data_completeness_pct'] < 100
    assert scores['metabolic']['inputs_missing']
    assert 'not a diagnosis' in scores['metabolic']['assessment_note'].lower()


def test_one_bp_document_can_score_cardiovascular_without_other_documents():
    ex = read_csv(b"Date,Patient ID,Systolic BP,Diastolic BP,Resting Heart Rate\n"
                  b"2026-11-20,HL-TEST-101,142,88,78\n"
                  b"2026-11-21,HL-TEST-101,138,86,76\n")
    scores = risk_model.score(ex.sheets)
    assert 'cardiovascular' in scores
    assert scores['cardiovascular']['sources_used'] == ['vitals']
    assert scores['cardiovascular']['inputs_available'] > 0
    assert 'metabolic' not in scores


def test_no_measurements_means_no_patient_specific_model_score():
    scores = risk_model.score({'Patient Profile': pd.DataFrame({'Field': ['Sex'], 'Value': ['Female']})})
    assert scores == {}


def test_repeated_lab_rows_across_separate_uploads_are_merged_once():
    first = {'Lab Results': pd.DataFrame([
        {'Date': pd.Timestamp('2026-11-20'), 'Test Name': 'Fasting glucose', 'Result': 96, 'Unit': 'mg/dL'}
    ])}
    second = {'Lab Results': pd.DataFrame([
        {'Date': pd.Timestamp('2026-11-20'), 'Test Name': 'Fasting glucose', 'Result': 96, 'Unit': 'mg/dL'},
        {'Date': pd.Timestamp('2026-11-21'), 'Test Name': 'Fasting glucose', 'Result': 94, 'Unit': 'mg/dL'},
    ])}
    merged = merge_workbooks([first, second])
    rows = merged['Lab Results']
    assert len(rows) == 2
    assert rows['Result'].tolist() == [96, 94]
    assert rows['Date'].dt.strftime('%Y-%m-%d').tolist() == ['2026-11-20', '2026-11-21']


def test_same_day_different_lab_values_are_not_collapsed_within_one_upload():
    ex = read_csv(b"Date,Patient ID,Test Name,Result,Unit\n"
                  b"2026-11-20,HL-TEST-101,Fasting glucose,96,mg/dL\n"
                  b"2026-11-20,HL-TEST-101,Fasting glucose,102,mg/dL\n")
    assert len(ex.sheets['Lab Results']) == 2
    assert ex.sheets['Lab Results']['Result'].tolist() == [96, 102]
