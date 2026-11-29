"""Read health values out of one uploaded document.

Patients upload documents one at a time: a lab report PDF, a blood-pressure export from a home monitor, a step
count export, or a full HealthLens workbook. Every document is turned into rows in the project's standard sheets
(Lab Results, Vitals Daily, Wearable Daily, ...), so all of a patient's documents can be combined into one record
(healthlens.data.merge_workbooks) and analysed together.

Supported:
  * Excel workbooks (.xlsx/.xlsm): the HealthLens format, or any sheet whose columns look like lab results,
    vitals, wearable data, symptoms, medications or cycles (sheet names do not matter).
  * CSV exports (.csv): the same table types.
  * Lab / clinic reports as text: PDF (with selectable text), Word (.docx) and .txt. Test names are matched with
    common variants (e.g. "LDL-C", "Hemoglobin A1c"), and SI units used in Canada (mmol/L, umol/L...) are converted.
  * Photos and scans (.png/.jpg): read only if the optional OCR tool Tesseract is installed; otherwise stored only.
Nothing here diagnoses anything: it only copies values that are written in the document.
"""
from __future__ import annotations

import io
import csv
import re
import zipfile
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

# Columns of the standard sheets (as in the HealthLens workbook format).
SHEET_COLUMNS = {
    'Patient Profile': ['Field', 'Value'],
    'Medical History': ['Date', 'Encounter / Type', 'Finding / Event', 'Status', 'Notes'],
    'Medication History': ['Medication ID', 'Medication', 'Dose', 'Frequency', 'Route', 'Start Date', 'End Date',
                           'Status', 'Indication', 'Tolerance / Adverse Effect', 'Change Rationale'],
    'Lab Results': ['Date', 'Test Name', 'Result', 'Unit', 'Reference Range'],
    'Vitals Daily': ['Date', 'Systolic BP', 'Diastolic BP', 'Resting HR', 'Weight kg', 'BMI', 'SpO2 %', 'Temp C',
                     'Respiratory Rate'],
    'Wearable Daily': ['Date', 'Steps', 'Sleep Hours', 'Active Minutes', 'Resting HR', 'HRV ms', 'Calories kcal',
                       'Sedentary Hours', 'Stress Score 1-10'],
    'Habits Weekly': ['Week', 'Week Start', 'Water L/day', 'Fruit/Veg servings/day', 'Exercise sessions/week',
                      'Caffeine cups/day', 'Alcohol drinks/week', 'Smoking', 'Late meals/week', 'Self-reported stress'],
    'Symptoms Timeline': ['Date', 'Symptom', 'Severity', 'Duration', 'Source'],
    'Encounters & Notes': ['Date', 'Encounter', 'Clinical Note'],
    'Medication Adherence': ['Month', 'Medication ID', 'Estimated Adherence %', 'Approx Missed Doses', 'Source'],
    'Women Health': ['Cycle', 'Start Date', 'Cycle Length', 'Bleeding Days', 'Symptoms', 'Severity'],
}
READING_SHEETS = ('Lab Results', 'Vitals Daily', 'Wearable Daily', 'Women Health', 'Habits Weekly', 'Symptoms Timeline',
                  'Medical History', 'Medication History', 'Encounters & Notes', 'Medication Adherence')

# ---------------------------------------------------------------- lab tests: names, units, conversions
# canonical name, dataset unit, name variants (longest are tried first, so "hemoglobin a1c" wins over "hemoglobin")
LAB_TESTS = [
    ('HbA1c', '%', ['hba1c', 'hb a1c', 'a1c', 'hemoglobin a1c', 'haemoglobin a1c', 'glycated hemoglobin',
                    'glycated haemoglobin', 'glycosylated hemoglobin',
                    # common OCR misreadings of "A1c" in photos and scans
                    'hemoglobin alc', 'haemoglobin alc', 'hemoglobin aic', 'hbalc', 'hb alc', 'hbaic']),
    ('Fasting glucose', 'mg/dL', ['fasting glucose', 'fasting blood glucose', 'fasting plasma glucose', 'glucose fasting',
                                  'glucose, fasting', 'fbg', 'fpg', 'glucose']),
    ('LDL cholesterol', 'mg/dL', ['ldl cholesterol', 'ldl-cholesterol', 'ldl-c', 'ldl c', 'ldl']),
    ('HDL cholesterol', 'mg/dL', ['hdl cholesterol', 'hdl-cholesterol', 'hdl-c', 'hdl c', 'hdl']),
    ('Total cholesterol', 'mg/dL', ['total cholesterol', 'cholesterol, total', 'cholesterol total', 'cholesterol']),
    ('Triglycerides', 'mg/dL', ['triglycerides', 'triglyceride', 'trig']),
    ('Hemoglobin', 'g/dL', ['hemoglobin', 'haemoglobin', 'hgb', 'hb']),
    ('eGFR', 'mL/min/1.73m²', ['egfr', 'estimated gfr', 'gfr']),
    ('Creatinine', 'mg/dL', ['creatinine', 'creat']),
    ('ALT', 'U/L', ['alanine aminotransferase', 'alt (sgpt)', 'sgpt', 'alt']),
    ('AST', 'U/L', ['aspartate aminotransferase', 'ast (sgot)', 'sgot', 'ast']),
    ('Platelets', 'x10^9/L', ['platelet count', 'platelets', 'plt']),
    ('WBC', 'x10^9/L', ['white blood cell count', 'white blood cells', 'white cell count', 'leukocytes', 'wbc']),
    ('Ferritin', 'ng/mL', ['ferritin']),
    ('Vitamin D', 'ng/mL', ['25-hydroxy vitamin d', '25-oh vitamin d', '25(oh)d', 'vitamin d, 25-hydroxy', 'vitamin d']),
    ('TSH', 'mIU/L', ['thyroid stimulating hormone', 'tsh']),
    ('Vitamin B12', 'pg/mL', ['vitamin b12', 'vitamin b-12', 'cobalamin', 'b12']),
    ('Potassium', 'mmol/L', ['potassium', 'k+']),
    ('Sodium', 'mmol/L', ['sodium', 'na+']),
    ('Free T4', 'ng/dL', ['free t4', 'free thyroxine', 'ft4']),
    ('Urine albumin/creatinine', 'mg/g', ['urine albumin/creatinine', 'albumin/creatinine ratio', 'albumin creatinine ratio',
                                         'uacr', 'acr']),
]
UNIT_OF = {name: unit for name, unit, _ in LAB_TESTS}
ALIASES = sorted(((alias, name) for name, _, variants in LAB_TESTS for alias in variants), key=lambda a: -len(a[0]))

# (test, unit written in the report) -> function converting to the dataset unit
_CHOL, _TG, _GLU = 38.67, 88.57, 18.016
CONVERSIONS = {
    ('Fasting glucose', 'mmol/l'): lambda v: v * _GLU,
    ('LDL cholesterol', 'mmol/l'): lambda v: v * _CHOL,
    ('HDL cholesterol', 'mmol/l'): lambda v: v * _CHOL,
    ('Total cholesterol', 'mmol/l'): lambda v: v * _CHOL,
    ('Triglycerides', 'mmol/l'): lambda v: v * _TG,
    ('HbA1c', 'mmol/mol'): lambda v: v / 10.929 + 2.15,
    ('HbA1c', 'fraction'): lambda v: v * 100,
    ('Creatinine', 'umol/l'): lambda v: v / 88.42,
    ('Hemoglobin', 'g/l'): lambda v: v / 10,
    ('Vitamin D', 'nmol/l'): lambda v: v / 2.496,
    ('Vitamin B12', 'pmol/l'): lambda v: v * 1.355,
    ('Free T4', 'pmol/l'): lambda v: v / 12.87,
    ('Urine albumin/creatinine', 'mg/mmol'): lambda v: v * 8.84,
}
# Units a test can be written in (normalised, see _unit_key; '' = no unit written). A value with any other unit
# belongs to a different test (e.g. a % next to "Hemoglobin" is really HbA1c misread) and is not recorded.
UNITS_OK = {
    'HbA1c': {'%', 'mmol/mol', 'fraction', ''}, 'Fasting glucose': {'mg/dl', 'mmol/l', ''},
    'LDL cholesterol': {'mg/dl', 'mmol/l', ''}, 'HDL cholesterol': {'mg/dl', 'mmol/l', ''},
    'Total cholesterol': {'mg/dl', 'mmol/l', ''}, 'Triglycerides': {'mg/dl', 'mmol/l', ''},
    'Hemoglobin': {'g/dl', 'g/l', ''}, 'eGFR': {'ml/min/1.73m2', ''}, 'Creatinine': {'mg/dl', 'umol/l', ''},
    'ALT': {'u/l', ''}, 'AST': {'u/l', ''}, 'Platelets': {'x10^9/l', ''}, 'WBC': {'x10^9/l', ''},
    'Ferritin': {'ng/ml', ''}, 'Vitamin D': {'ng/ml', 'nmol/l', ''}, 'TSH': {'miu/l', ''},
    'Vitamin B12': {'pg/ml', 'pmol/l', ''}, 'Potassium': {'mmol/l', ''}, 'Sodium': {'mmol/l', ''},
    'Free T4': {'ng/dl', 'pmol/l', ''}, 'Urine albumin/creatinine': {'mg/g', 'mg/mmol', ''},
}
# Values outside these limits (in the dataset unit) cannot be real results: a misread number is skipped, not recorded.
PLAUSIBLE = {
    'HbA1c': (3, 20), 'Fasting glucose': (30, 700), 'LDL cholesterol': (10, 500), 'HDL cholesterol': (5, 200),
    'Total cholesterol': (50, 700), 'Triglycerides': (10, 3000), 'Hemoglobin': (3, 25), 'eGFR': (1, 200),
    'Creatinine': (0.1, 20), 'ALT': (1, 5000), 'AST': (1, 5000), 'Platelets': (5, 2000), 'WBC': (0.1, 200),
    'Ferritin': (1, 10000), 'Vitamin D': (2, 200), 'TSH': (0.001, 150), 'Vitamin B12': (50, 5000),
    'Potassium': (1.5, 10), 'Sodium': (100, 180), 'Free T4': (0.1, 10), 'Urine albumin/creatinine': (0, 10000),
}


def plausible(test: str, value: float, unit: str) -> bool:
    """The unit fits the test and the value (already in the dataset unit) is physically possible."""
    if test not in UNITS_OK:
        return True
    key = _unit_key(unit)
    if key not in UNITS_OK[test] and _unit_key(UNIT_OF[test]) != key:
        return False
    lo, hi = PLAUSIBLE[test]
    return lo <= value <= hi


DECIMALS = {'HbA1c': 1, 'Creatinine': 2, 'Hemoglobin': 1, 'Free T4': 2, 'TSH': 2, 'WBC': 1, 'Potassium': 1}

_UNIT_WORDS = r'(mmol/mol|mmol/l|mg/dl|umol/l|µmol/l|μmol/l|g/dl|g/l|nmol/l|pmol/l|ng/ml|pg/ml|ug/l|µg/l|u/l|iu/l|' \
              r'miu/l|uiu/ml|µiu/ml|mg/g|mg/mmol|ml/min/1\.73\s?m(?:²|2|\^2)?|ml/min|x\s?10\^?9/l|10\^9/l|10\*9/l|' \
              r'x10e9/l|k/ul|10\^3/ul|thou/ul|%|meq/l)'


def _unit_key(unit: str) -> str:
    u = (unit or '').strip().lower().replace('µ', 'u').replace('μ', 'u').replace(' ', '').replace('²', '2').replace('^2', '2')
    if u.startswith('ml/min'):
        return 'ml/min/1.73m2'
    return {'mg/dl': 'mg/dl', 'iu/l': 'u/l', 'uiu/ml': 'miu/l', 'meq/l': 'mmol/l', 'ug/l': 'ng/ml',
            'k/ul': 'x10^9/l', '10^3/ul': 'x10^9/l', 'thou/ul': 'x10^9/l', '10^9/l': 'x10^9/l', '10*9/l': 'x10^9/l',
            'x10e9/l': 'x10^9/l'}.get(u, u)


def canonical_test(name) -> str | None:
    """'LDL-C', 'Hemoglobin A1c', 'Cholesterol, Total' -> the dataset's test name (None if not a known test)."""
    text = ' ' + re.sub(r'\s+', ' ', str(name).lower()) + ' '
    for alias, canon in ALIASES:
        if re.search(r'(?<![a-z0-9])' + re.escape(alias) + r'(?![a-z0-9])', text):
            return canon
    return None


def convert(test: str, value: float, unit: str) -> tuple[float, str, bool]:
    """Value in the dataset unit. Returns (value, unit, converted?)."""
    key = _unit_key(unit)
    if test == 'HbA1c' and not unit and value < 1:          # 0.062 written as a fraction
        key = 'fraction'
    fn = CONVERSIONS.get((test, key))
    target = UNIT_OF.get(test, unit)
    if fn:
        dec = DECIMALS.get(test, 0)
        return (round(fn(value), dec) if dec else round(fn(value))), target, True
    if not unit or _unit_key(unit) == _unit_key(target):
        return value, target, False
    return value, unit, False


def convert_range(test: str, text: str, unit: str) -> str:
    """'3.5-5.0' in mmol/L -> the same range in the dataset unit, written like the dataset ('<100', '70–99')."""
    if text is None or (not isinstance(text, str) and pd.isna(text)):
        return ''
    t = str(text).strip()
    fn = CONVERSIONS.get((test, _unit_key(unit)))
    nums = re.findall(r'\d+(?:\.\d+)?', t)
    if not nums:
        return t
    dec = DECIMALS.get(test, 0)
    fmt = (lambda v: f'{fn(float(v)):.{dec}f}') if fn else (lambda v: v)
    if re.search(r'\d\s*(?:-|–|to)\s*\d', t) and len(nums) >= 2:
        return f'{fmt(nums[0])}–{fmt(nums[1])}'
    if re.search(r'[<≤]', t):
        return f'<{fmt(nums[0])}'
    if re.search(r'[>≥]', t):
        return f'>{fmt(nums[0])}'
    return t


# ---------------------------------------------------------------- result of reading one document
@dataclass
class Extraction:
    sheets: dict = field(default_factory=dict)        # sheet name -> DataFrame (standard columns)
    kind: str = 'other'                                # workbook | table | report | image | other
    note: str = ''                                     # what was found, shown on the Documents page
    converted: int = 0                                 # values converted from other units
    identity_conflict: str = ''                         # multiple distinct patient IDs in one file

    @property
    def readings(self) -> int:
        # Only dated measurements can enter a patient's time-series record. Undated rows remain
        # visible in the extracted workbook for review, but the upload is stored as a document only.
        total = 0
        dated_measurement_sheets = ('Lab Results', 'Vitals Daily', 'Wearable Daily', 'Women Health', 'Habits Weekly')
        for name, frame in self.sheets.items():
            if name not in READING_SHEETS or frame is None or frame.empty:
                continue
            if name in dated_measurement_sheets:
                date_col = 'Start Date' if name == 'Women Health' else 'Date'
                if date_col in frame.columns:
                    total += int(pd.to_datetime(frame[date_col], errors='coerce').notna().sum())
            else:
                # Context records (medications, history, symptoms, adherence, notes) are useful
                # without a measurement date and still establish a patient record.
                total += len(frame)
        return total

    @property
    def patient_id(self) -> str:
        prof = self.sheets.get('Patient Profile')
        if prof is None:
            return ''
        for f, v in zip(prof['Field'], prof['Value']):
            if str(f).strip().casefold() == 'patient id' and not pd.isna(v) and str(v).strip():
                return str(v).strip()
        return ''


def _norm(text) -> str:
    return re.sub(r'[^a-z0-9%]+', ' ', str(text).lower()).strip()


def _find(columns, *names, exclude=()):
    """The first column whose normalised header equals or starts with one of the names."""
    cols = {c: _norm(c) for c in columns}
    for name in names:
        n = _norm(name)
        for c, h in cols.items():
            if (h == n or h.startswith(n + ' ') or h.endswith(' ' + n)) and not any(_norm(x) in h for x in exclude):
                return c
    return None


def _dates(series):
    from .data import to_datetime                        # Excel serial numbers and text dates
    return to_datetime(series)


# ---------------------------------------------------------------- tables (Excel sheets and CSV files)
def _lab_table(df) -> pd.DataFrame | None:
    test = _find(df.columns, 'test name', 'test', 'analyte', 'component', 'lab test', 'investigation', 'parameter', 'name')
    value = _find(df.columns, 'result', 'value', 'result value', 'observed value', 'reading')
    date_c = _find(df.columns, 'date', 'collection date', 'collected', 'date collected', 'test date', 'specimen date',
                   'result date', 'date time')
    if not (test and value and date_c):
        return None
    unit = _find(df.columns, 'unit', 'units', 'uom')
    ref = _find(df.columns, 'reference range', 'reference', 'ref range', 'normal range', 'range', 'reference interval')
    rows, converted = [], 0
    for _, r in df.iterrows():
        canon = canonical_test(r[test]) or (str(r[test]).strip() if not pd.isna(r[test]) else None)
        raw = pd.to_numeric(str(r[value]).replace(',', '').strip().lstrip('<>≤≥ '), errors='coerce') if not pd.isna(r[value]) else np.nan
        if canon is None or pd.isna(raw):
            continue
        u = '' if unit is None or pd.isna(r[unit]) else str(r[unit]).strip()
        v, u2, did = convert(canon, float(raw), u) if canon in UNIT_OF else (float(raw), u, False)
        if canon in UNIT_OF and not plausible(canon, v, u):
            continue
        converted += did
        rr = '' if ref is None else (convert_range(canon, r[ref], u) if canon in UNIT_OF else ('' if pd.isna(r[ref]) else str(r[ref])))
        rows.append({'Date': r[date_c], 'Test Name': canon, 'Result': v, 'Unit': u2, 'Reference Range': rr})
    out = pd.DataFrame(rows, columns=SHEET_COLUMNS['Lab Results'])
    if len(out):
        out['Date'] = _dates(out['Date'])
    out.attrs['converted'] = converted
    return out


_VITALS = {'Systolic BP': ('systolic', 'sys', 'sbp', 'systolic bp', 'systolic mmhg'),
           'Diastolic BP': ('diastolic', 'dia', 'dbp', 'diastolic bp', 'diastolic mmhg'),
           'Resting HR': ('resting hr', 'pulse', 'heart rate', 'hr', 'resting heart rate', 'pulse bpm', 'resting pulse', 'average heart rate', 'rhr'),
           'Weight kg': ('weight kg', 'weight', 'body weight', 'weight in kg', 'body mass'),
           'BMI': ('bmi', 'body mass index'),
           'SpO2 %': ('spo2 %', 'spo2', 'oxygen saturation', 'o2 sat', 'blood oxygen', 'oxygen'),
           'Temp C': ('temp c', 'temperature', 'temp', 'body temperature', 'body temp'),
           'Respiratory Rate': ('respiratory rate', 'resp rate', 'breaths per minute')}
_WEARABLE = {'Steps': ('steps', 'step count', 'daily steps', 'total steps', 'steps per day'),
             'Sleep Hours': ('sleep hours', 'sleep', 'hours asleep', 'sleep duration', 'time asleep', 'sleep time', 'sleep minutes', 'sleep min'),
             'Active Minutes': ('active minutes', 'activity minutes', 'exercise minutes', 'active min', 'move minutes', 'active time'),
             'Resting HR': ('resting hr', 'resting heart rate', 'resting heart rate bpm', 'resting pulse', 'average heart rate', 'rhr'),
             'HRV ms': ('hrv ms', 'hrv', 'heart rate variability', 'rmssd'),
             'Calories kcal': ('calories kcal', 'calories', 'active calories', 'energy burned', 'calories burned'),
             'Sedentary Hours': ('sedentary hours', 'sedentary', 'sedentary time'),
             'Stress Score 1-10': ('stress score 1 10', 'stress score', 'stress', 'stress level')}

_ADDITIVE_WEARABLE = {'Steps', 'Active Minutes', 'Calories kcal'}

def _measure_for_label(label, mapping):
    key = _norm(label)
    for target, aliases in mapping.items():
        for alias in aliases:
            a = _norm(alias)
            if key == a or key.startswith(a + ' ') or key.endswith(' ' + a) or (' ' + a + ' ') in (' ' + key + ' '):
                return target
    return None



def _measure_table(df, mapping, sheet) -> pd.DataFrame | None:
    date_c = _find(df.columns, 'date', 'day', 'measurement date', 'date time', 'datetime', 'timestamp', 'recorded date', exclude=('birth', 'dob'))
    if not date_c:
        return None
    out = pd.DataFrame({'Date': _dates(df[date_c])})
    found = 0
    metric_c = _find(df.columns, 'metric', 'measure', 'measurement', 'signal', 'reading type', 'parameter', 'type')
    value_c = _find(df.columns, 'value', 'reading', 'result', 'measurement value')
    unit_c = _find(df.columns, 'unit', 'units', 'uom')
    if metric_c is not None and value_c is not None:
        # Long-form export: one row per measurement (Date, Metric, Value, Unit).
        parsed = []
        for _, row in df.iterrows():
            target = _measure_for_label(row[metric_c], mapping)
            if target is None:
                continue
            value = pd.to_numeric(str(row[value_c]).replace(',', '').strip(), errors='coerce')
            if pd.isna(value):
                continue
            unit = '' if unit_c is None or pd.isna(row[unit_c]) else str(row[unit_c]).strip()
            label_unit = str(row[metric_c])
            if not unit:
                m = re.search(r'[\[(]([^)\]]+)[)\]]', label_unit)
                unit = m.group(1).strip() if m else ''
            if target == 'Weight kg' and re.search(r'\b(lb|lbs|pound)\b', unit.lower()):
                value = float(value) / 2.2046
            if target == 'Temp C' and re.search(r'\b(f|fahrenheit)\b', unit.lower()):
                value = (float(value) - 32) / 1.8
            if target == 'Sleep Hours' and re.search(r'\b(min|mins|minutes)\b', unit.lower()):
                value = float(value) / 60
            if target == 'Sedentary Hours' and re.search(r'\b(min|mins|minutes)\b', unit.lower()):
                value = float(value) / 60
            if target == 'Active Minutes' and re.search(r'\b(h|hr|hrs|hour|hours)\b', unit.lower()):
                value = float(value) * 60
            parsed.append((row[date_c], target, float(value)))
        if parsed:
            long = pd.DataFrame(parsed, columns=['Date', 'Metric', 'Value'])
            long['Date'] = _dates(long['Date'])
            long = long.dropna(subset=['Date'])
            out = pd.DataFrame({'Date': long['Date'].drop_duplicates().sort_values().reset_index(drop=True)})
            for target in mapping:
                subset = long[long['Metric'] == target]
                if len(subset):
                    agg = 'sum' if target in _ADDITIVE_WEARABLE and sheet == 'Wearable Daily' else 'mean'
                    vals = subset.groupby(subset['Date'].dt.normalize())['Value'].agg(agg).round(2)
                    out[target] = out['Date'].dt.normalize().map(vals)
                    found += 1
    # Wide-form export: one column per metric.
    for target, names in mapping.items():
        col = _find([c for c in df.columns if c != date_c and c != metric_c and c != value_c], *names)
        if col is not None and target not in out.columns:
            vals = pd.to_numeric(df[col].astype(str).str.replace(',', '').str.extract(r'(-?\d+(?:\.\d+)?)')[0], errors='coerce')
            if target == 'Weight kg' and re.search(r'\b(lbs?|pounds?)\b', str(col).lower()):
                vals = (vals / 2.2046).round(1)
            if target == 'Temp C' and re.search(r'\b(f|fahrenheit)\b', str(col).lower()):
                vals = ((vals - 32) / 1.8).round(1)
            if target == 'Sleep Hours' and re.search(r'\b(min|mins|minutes)\b', str(col).lower()):
                vals = (vals / 60).round(2)
            if target == 'Sedentary Hours' and re.search(r'\b(min|mins|minutes)\b', str(col).lower()):
                vals = (vals / 60).round(2)
            if target == 'Active Minutes' and re.search(r'\b(h|hr|hrs|hour|hours)\b', str(col).lower()):
                vals = (vals * 60).round(2)
            out[target] = vals
            found += 1
    if sheet == 'Vitals Daily' and 'Systolic BP' not in out:
        bp = _find(df.columns, 'blood pressure', 'bp', 'blood pressure reading')
        if bp is not None:
            parts = df[bp].astype(str).str.extract(r'(\d{2,3})\s*/\s*(\d{2,3})')
            out['Systolic BP'] = pd.to_numeric(parts[0], errors='coerce')
            out['Diastolic BP'] = pd.to_numeric(parts[1], errors='coerce')
            found += 2
    if not found:
        return None
    out = out[out['Date'].notna()]
    values = [c for c in out.columns if c != 'Date']
    out = out[out[values].notna().any(axis=1)]
    if len(out) and out['Date'].duplicated().any():
        # Daily totals are summed; instantaneous measures are averaged.
        out = out.copy()
        out['Date'] = out['Date'].dt.normalize()
        agg = {c: ('sum' if c in _ADDITIVE_WEARABLE and sheet == 'Wearable Daily' else 'mean') for c in values}
        out = out.groupby('Date', as_index=False)[values].agg(agg).round(2)
    return out.reindex(columns=[c for c in SHEET_COLUMNS[sheet] if c in out.columns or c == 'Date'])


def _symptoms_table(df):
    d, s = _find(df.columns, 'date'), _find(df.columns, 'symptom', 'symptoms')
    if not (d and s):
        return None
    out = pd.DataFrame({'Date': _dates(df[d]), 'Symptom': df[s]})
    for col, names in (('Severity', ('severity',)), ('Duration', ('duration',)), ('Source', ('source',))):
        c = _find(df.columns, *names)
        out[col] = df[c] if c else None
    return out[out['Date'].notna() & out['Symptom'].notna()]


def _cycles_table(df):
    start = _find(df.columns, 'start date', 'period start', 'cycle start')
    length = _find(df.columns, 'cycle length', 'length')
    if not (start and length):
        return None
    out = pd.DataFrame({'Cycle': range(1, len(df) + 1), 'Start Date': _dates(df[start]),
                        'Cycle Length': pd.to_numeric(df[length], errors='coerce')})
    for col, names in (('Bleeding Days', ('bleeding days', 'period length', 'period days')), ('Symptoms', ('symptoms',)),
                       ('Severity', ('severity',))):
        c = _find(df.columns, *names)
        out[col] = df[c] if c else None
    return out[out['Start Date'].notna()]


def _medications_table(df):
    med = _find(df.columns, 'medication', 'drug', 'medicine')
    if not med or _find(df.columns, 'estimated adherence %', 'adherence'):
        return None
    out = pd.DataFrame({'Medication': df[med]})
    for col in SHEET_COLUMNS['Medication History'][2:]:
        c = _find(df.columns, col)
        out[col] = _dates(df[c]) if c and 'Date' in col else (df[c] if c else None)

    # Some report tables are flattened/misaligned by OCR or DOCX table extraction. Do not
    # turn headers, section labels or vital-sign fragments into medication records.
    header_or_noise = {
        'medication', 'medications', 'medicine', 'medicines', 'drug', 'drugs', 'treatment',
        'vitals', 'date blood pressure pulse weight', 'blood pressure', 'pulse', 'weight',
        'medication history', 'current medications', 'medication list', 'name', 'drug name',
    }
    def valid_medication(value):
        if pd.isna(value): return False
        name = str(value).strip()
        norm = _norm(name)
        if not norm or norm in header_or_noise or norm in {_norm(x) for x in header_or_noise}: return False
        # Reject numeric fragments and common vital-sign row fragments such as '/76 70 64.0 kg'.
        if not re.search(r'[A-Za-z]{2,}', name): return False
        if re.match(r'^/?\d{2,3}\s', name): return False
        if any(term in norm for term in ('blood pressure', 'systolic', 'diastolic', 'pulse', 'weight', 'vitals')): return False
        if norm.startswith(('date ', 'medication id ', 'dose ', 'frequency ', 'route ')): return False
        return True
    out = out[out['Medication'].map(valid_medication)].copy()
    if out.empty: return None
    out.insert(0, 'Medication ID', [f'MED-{i + 1:02d}' for i in range(len(out))])
    return out.reindex(columns=SHEET_COLUMNS['Medication History'])


def _long_lab_table(df):
    test = _find(df.columns, 'metric', 'measure', 'test name', 'test', 'analyte', 'parameter', 'investigation')
    value = _find(df.columns, 'value', 'reading', 'result', 'result value')
    date_c = _find(df.columns, 'date', 'collection date', 'collected', 'date collected', 'test date', 'specimen date', 'timestamp', exclude=('birth', 'dob'))
    if not (test and value and date_c):
        return None
    unit = _find(df.columns, 'unit', 'units', 'uom')
    ref = _find(df.columns, 'reference range', 'reference', 'ref range', 'normal range', 'range', 'reference interval')
    rows, converted = [], 0
    for _, r in df.iterrows():
        canon = canonical_test(r[test])
        raw = pd.to_numeric(str(r[value]).replace(',', '').strip().lstrip('<>≤≥ '), errors='coerce') if not pd.isna(r[value]) else np.nan
        if not canon or pd.isna(raw): continue
        u = '' if unit is None or pd.isna(r[unit]) else str(r[unit]).strip()
        v, u2, did = convert(canon, float(raw), u)
        if not plausible(canon, v, u): continue
        converted += did
        rr = '' if ref is None or pd.isna(r[ref]) else convert_range(canon, r[ref], u)
        rows.append({'Date': r[date_c], 'Test Name': canon, 'Result': v, 'Unit': u2, 'Reference Range': rr})
    out = pd.DataFrame(rows, columns=SHEET_COLUMNS['Lab Results'])
    if len(out): out['Date'] = _dates(out['Date'])
    out.attrs['converted'] = converted
    return out if len(out) else None


def table_to_sheets(df: pd.DataFrame, hint: str = '') -> dict[str, pd.DataFrame]:
    """Recognise one or more data types in a table and normalise them to standard sheets."""
    df = df.dropna(how='all').dropna(axis=1, how='all').copy()
    if df.empty:
        return {}
    df.columns = [str(c).strip() for c in df.columns]
    out = {}
    long_lab = _long_lab_table(df)
    if long_lab is not None:
        out['Lab Results'] = long_lab
    else:
        lab = _lab_table(df)
        if lab is not None and len(lab): out['Lab Results'] = lab
    # Parse wide or long daily tables independently: a long table can contain both vitals and wearable rows.
    wear = _measure_table(df, _WEARABLE, 'Wearable Daily')
    if wear is not None and len(wear): out['Wearable Daily'] = wear
    vit = _measure_table(df, _VITALS, 'Vitals Daily')
    if vit is not None and len(vit):
        vit_cols = [c for c in vit.columns if c != 'Date']
        wear_cols = [c for c in wear.columns if c != 'Date'] if wear is not None else []
        # A wearable's resting HR is not a separate vital-sign log unless the table also has other vitals.
        if vit_cols == ['Resting HR'] and 'Resting HR' in wear_cols:
            vit = None
        if vit is not None: out['Vitals Daily'] = vit
    for builder, sheet in ((_cycles_table, 'Women Health'), (_symptoms_table, 'Symptoms Timeline'),
                           (_medications_table, 'Medication History')):
        t = builder(df)
        if t is not None and len(t): out[sheet] = t
    return out

def table_to_sheet(df: pd.DataFrame, hint: str = '') -> tuple[str, pd.DataFrame] | None:
    """Compatibility wrapper returning the first recognised sheet from table_to_sheets."""
    found = table_to_sheets(df, hint)
    return next(iter(found.items())) if found else None


def _standard_sheet_name(name: str) -> str | None:
    n = _norm(name)
    for sheet in SHEET_COLUMNS:
        if _norm(sheet) == n:
            return sheet
    aliases = {'labs': 'Lab Results', 'lab': 'Lab Results', 'lab results': 'Lab Results', 'bloodwork': 'Lab Results',
               'vitals': 'Vitals Daily', 'wearable': 'Wearable Daily', 'profile': 'Patient Profile',
               'patient': 'Patient Profile', 'medications': 'Medication History', 'symptoms': 'Symptoms Timeline',
               'cycles': 'Women Health', 'womens health': 'Women Health', 'habits': 'Habits Weekly'}
    return aliases.get(n)


def _profile_from_table(df) -> pd.DataFrame | None:
    if {'Field', 'Value'} <= set(map(str, df.columns)):
        return df[['Field', 'Value']]
    return None


def _header_score(values):
    vals = [_norm(v) for v in values if not pd.isna(v)]
    score = 0
    joined = ' '.join(vals)
    if any(v in joined for v in ('date', 'day', 'timestamp')): score += 2
    if any(v in joined for v in ('test', 'analyte', 'parameter', 'result', 'value', 'metric', 'measure')): score += 2
    if any(any(_norm(a) in v for v in vals) for a in ('systolic', 'diastolic', 'blood pressure', 'bp', 'steps', 'sleep', 'pulse', 'heart rate', 'weight', 'bmi', 'spo2', 'temperature', 'cycle length', 'period start', 'medication', 'medicine', 'drug', 'diagnosis', 'condition', 'symptom', 'finding')): score += 2
    if any(v in joined for v in ('patient id', 'patient name', 'name')): score += 1
    return score

def _header_row(raw_df, limit=12):
    best, best_score = 0, 0
    for i in range(min(limit, len(raw_df))):
        score = _header_score(raw_df.iloc[i].tolist())
        if score > best_score:
            best, best_score = i, score
    return best if best_score >= 3 else 0

def _normalise_table_headers(df):
    df = df.copy()
    df.columns = [str(c).strip() for c in df.columns]
    return df


def read_workbook(raw: bytes) -> Extraction:
    raw_book = pd.read_excel(io.BytesIO(raw), sheet_name=None, header=None, engine='openpyxl')
    book = {}
    for sheet_name, raw_df in raw_book.items():
        if raw_df.empty:
            book[sheet_name] = pd.DataFrame()
            continue
        header_i = _header_row(raw_df)
        frame = raw_df.iloc[header_i + 1:].copy()
        frame.columns = raw_df.iloc[header_i].tolist()
        frame = _normalise_table_headers(frame)
        book[sheet_name] = frame
    ex = Extraction(kind='workbook')
    workbook_ids = set()
    for name, df in book.items():
        id_col = _find(df.columns, 'patient id', 'patient identifier', 'patient number')
        if id_col is not None:
            workbook_ids.update(str(v).strip() for v in df[id_col].dropna() if str(v).strip())
        std = _standard_sheet_name(name)
        if std == 'Patient Profile':
            prof = _profile_from_table(df)
            if prof is not None:
                ex.sheets['Patient Profile'] = prof
                profile_ids = {str(v).strip() for f, v in zip(prof['Field'], prof['Value'])
                               if str(f).strip().casefold() == 'patient id' and str(v).strip()}
                if len(profile_ids) > 1:
                    ex.identity_conflict = 'The workbook Patient Profile contains multiple distinct Patient IDs: ' + ', '.join(sorted(profile_ids))
            continue
        if std and set(SHEET_COLUMNS[std]) <= set(map(str, df.columns)):
            ex.sheets[std] = df                           # already in the standard format: kept exactly as written
            continue
        found = table_to_sheets(df, name)
        if found:
            for sheet, table in found.items():
                ex.converted += table.attrs.get('converted', 0)
                ex.sheets[sheet] = pd.concat([ex.sheets[sheet], table], ignore_index=True) if sheet in ex.sheets else table
    if len(workbook_ids) > 1:
        ex.identity_conflict = 'The workbook contains multiple distinct Patient IDs: ' + ', '.join(sorted(workbook_ids))
    elif len(workbook_ids) == 1:
        pid = next(iter(workbook_ids))
        profile = ex.sheets.get('Patient Profile')
        if profile is None:
            ex.sheets['Patient Profile'] = pd.DataFrame([('Patient ID', pid)], columns=['Field', 'Value'])
        else:
            existing = {str(v).strip() for f, v in zip(profile['Field'], profile['Value'])
                        if str(f).strip().casefold() == 'patient id' and str(v).strip()}
            if existing and existing != {pid}:
                ex.identity_conflict = 'The workbook contains conflicting Patient IDs: ' + ', '.join(sorted(existing | {pid}))
            elif not existing:
                ex.sheets['Patient Profile'] = pd.concat([profile, pd.DataFrame([('Patient ID', pid)], columns=['Field', 'Value'])], ignore_index=True)
    return ex


def read_csv(raw: bytes) -> Extraction:
    text = None
    for enc in ('utf-8-sig', 'cp1252', 'latin-1'):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    try:
        sample = (text or '')[:4096]
        try:
            dialect = csv.Sniffer().sniff(sample, delimiters=',;\t|')
            delimiter = dialect.delimiter
        except csv.Error:
            delimiter = ','
        parsed_rows = list(csv.reader(io.StringIO(text or ''), delimiter=delimiter))
        # Health exports often begin with metadata lines (2 columns) before a 5-column data header.
        # Pad ragged rows rather than letting pandas reject the entire file.
        width = max((len(row) for row in parsed_rows), default=0)
        if not width:
            return Extraction(kind='table', note='The CSV file is empty.')
        raw_df = pd.DataFrame([row + [''] * (width - len(row)) for row in parsed_rows])
        header_i = _header_row(raw_df)
        df = raw_df.iloc[header_i + 1:].copy()
        df.columns = raw_df.iloc[header_i].tolist()
        df = _normalise_table_headers(df)
    except Exception:
        return Extraction(kind='table', note='The CSV file could not be read as a table.')
    ex = Extraction(kind='table')
    named = next((c for c in df.columns if _norm(c) in ('patient name', 'name', 'full name')), None)
    names = {clean_name(v) for v in df[named].dropna()} - {''} if named is not None else set()
    if named is not None:
        df = df.drop(columns=[named])
    who = _find(df.columns, 'patient id', 'patient', 'user id')      # exports that name the patient
    if who is not None:
        ids = {str(v).strip() for v in df[who].dropna() if str(v).strip()}
        if len(ids) == 1:
            ex.sheets['Patient Profile'] = pd.DataFrame([('Patient ID', ids.pop())], columns=['Field', 'Value'])
        elif len(ids) > 1:
            ex.identity_conflict = 'The file contains multiple distinct Patient IDs: ' + ', '.join(sorted(ids))
        df = df.drop(columns=[who])
    if len(names) == 1:
        row = pd.DataFrame([('Name', names.pop())], columns=['Field', 'Value'])
        prof = ex.sheets.get('Patient Profile')
        ex.sheets['Patient Profile'] = row if prof is None else pd.concat([prof, row], ignore_index=True)
    found = table_to_sheets(df)
    if found:
        ex.sheets.update(found)
        ex.converted = sum(table.attrs.get('converted', 0) for table in found.values())
    return ex


# ---------------------------------------------------------------- lab and clinic reports (text)
_MONTHS = 'jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec'
_DATE = (r'(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{2,4}|\d{1,2}-\d{1,2}-\d{4}|'
         rf'(?:{_MONTHS})[a-z]*\.?\s+\d{{1,2}},?\s+\d{{4}}|\d{{1,2}}\s+(?:{_MONTHS})[a-z]*\.?\s+\d{{4}})')
_REPORT_DATE = re.compile(r'(?:collected|collection date|date collected|specimen collected|sample date|date of collection|'
                          r'test date|date of service|visit date|report date|date reported|reported|date)\s*(?:on)?\s*[:\-]?\s*'
                          + _DATE, re.I)
_NUM = r'(\d+(?:\.\d+)?)'


def parse_date(text: str):
    t = text.strip().replace('.', '')
    try:
        if re.fullmatch(r'\d{1,2}/\d{1,2}/\d{2,4}', t):
            a, b, y = (int(x) for x in t.split('/'))
            y = y + 2000 if y < 100 else y
            month, day = (a, b) if a <= 12 else (b, a)        # North-American month/day unless that is impossible
            return pd.Timestamp(datetime(y, month, day))
        return pd.Timestamp(pd.to_datetime(t, dayfirst=bool(re.match(r'\d{1,2}\s+[a-z]', t, re.I))))
    except (ValueError, TypeError):
        return None


def _report_date(text: str):
    # Prefer explicit measurement/report dates. Never interpret DOB/birth-date as a test date.
    explicit = re.compile(r'(?:collected|collection date|date collected|specimen collected|sample date|date of collection|'
                         r'test date|date of service|visit date|report date|date reported|reported on)\s*(?:on)?\s*[:\-]?\s*' + _DATE, re.I)
    for m in explicit.finditer(text):
        d = parse_date(m.group(1))
        if d is not None and 1990 < d.year and d <= pd.Timestamp.now() + pd.Timedelta(days=1):
            return d
    # Fallback only to unlabelled dates that are not on a DOB/birth-date line.
    for m in re.finditer(_DATE, text, re.I):
        context = text[max(0, m.start()-35):m.start()].lower()
        if re.search(r'(?:dob|date\s+of\s+birth|birth\s+date)\s*[:\-]?\s*$', context):
            continue
        d = parse_date(m.group(1))
        if d is not None and 2000 < d.year and d <= pd.Timestamp.now() + pd.Timedelta(days=1):
            return d
    return None


_NAME_STOP = r'(?=\s{2,}|\s*\b(?:patient\s*(?:id|identifier|no|number)|sex|gender|dob|date\s+of\s+birth|birth\s+date|age|mrn)\b|\s*$)'


def clean_name(value) -> str:
    """A patient name as printed, tidied: '(synthetic)'-style notes, titles and extra spaces removed."""
    v = re.sub(r'\(.*?\)', ' ', str(value or ''))
    v = re.sub(r'\b(?:mr|mrs|ms|miss|dr)\.?\s+', ' ', v, flags=re.I)
    v = ' '.join(v.replace('\u00a0', ' ').split()).strip(' ,.;:-')
    return v if re.fullmatch(r"[A-Za-z][A-Za-z .,'-]{1,60}", v) and len(re.findall(r'[A-Za-z]', v)) >= 2 else ''


def _profile_from_text(text: str) -> pd.DataFrame | None:
    fields = []
    m = re.search(r'(?:patient\s*name|^[ \t]*(?:full\s+)?name)\s*:\s*(.+?)' + _NAME_STOP, text, re.I | re.M)
    name = clean_name(m.group(1)) if m else ''
    if name:
        fields.append(('Name', name))
    m = re.search(r'(?:patient\s*(?:id|identifier|no\.?|number|#)|^[ \t]*id)\s*[:#]?\s*([A-Za-z0-9][A-Za-z0-9_-]{1,30})', text, re.I | re.M)
    if m:
        fields.append(('Patient ID', m.group(1)))
    m = re.search(r'\b(?:sex|gender)\s*[:\-]?\s*(female|male|f|m)\b', text, re.I)
    if m:
        fields.append(('Sex', {'f': 'Female', 'm': 'Male'}.get(m.group(1).lower(), m.group(1).title())))
    m = re.search(r'\b(?:dob|date of birth|birth date)\s*[:\-]?\s*' + _DATE, text, re.I)
    dob = parse_date(m.group(1)) if m else None
    if dob is not None and not (1900 < dob.year and dob <= pd.Timestamp.now()):
        dob = None
    if dob is not None:              # kept as a fact: it is compared with the patient's confirmed date of birth
        fields.append(('Date of Birth', dob.strftime('%Y-%m-%d')))
    m = re.search(r'\bage\s*[:\-]?\s*(\d{1,3})\b', text, re.I)
    if m and 0 < int(m.group(1)) < 120:
        fields.append(('Age', int(m.group(1))))
    elif dob is not None:
        today = date.today()
        fields.append(('Age', today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))))
    return pd.DataFrame(fields, columns=['Field', 'Value']) if fields else None


def _labs_from_text(text: str, when) -> tuple[pd.DataFrame, int]:
    rows, converted, seen = [], 0, set()
    for line in text.splitlines():
        line_date_match = re.search(_DATE, line, re.I)
        line_date = parse_date(line_date_match.group(1)) if line_date_match else when
        if line_date is None or pd.isna(line_date):
            line_date = when
        low = ' ' + re.sub(r'\s+', ' ', line.lower()) + ' '
        for alias, canon in ALIASES:
            m = re.search(r'(?<![a-z0-9])' + re.escape(alias) + r'(?![a-z0-9])', low)
            if not m:
                continue
            rest = low[m.end():]
            rest = re.sub(r'^\s*(\([^)]*\)|,?\s*(?:serum|plasma|blood|calc(?:ulated)?|direct|total|fasting|random))\s*', ' ', rest)
            v = re.search(r'(?<![\d.])[<>≤≥]?\s*' + _NUM + r'(?![\d/])', rest)
            if not v:
                break
            after = rest[v.end():]
            u = re.match(r'\s*(?:[hl]\b|\*|high|low)?\s*' + _UNIT_WORDS, after, re.I)
            unit = u.group(1) if u else ''
            if not unit and canon == 'HbA1c' and '%' in rest[:v.end() + 3]:
                unit = '%'
            ref = re.search(r'(\d+(?:\.\d+)?\s*(?:-|–|to)\s*\d+(?:\.\d+)?|[<>≤≥]\s*=?\s*\d+(?:\.\d+)?)', after[(u.end() if u else 0):])
            value, unit2, did = convert(canon, float(v.group(1)), unit)
            if not plausible(canon, value, unit):
                break                                        # wrong unit for this test, or a misread number
            key = (canon, str(line_date), value)
            if key not in seen:
                rows.append({'Date': line_date, 'Test Name': canon, 'Result': value, 'Unit': unit2,
                             'Reference Range': convert_range(canon, ref.group(1), unit) if ref else ''})
                seen.add(key)
                converted += did
            break
    return pd.DataFrame(rows, columns=SHEET_COLUMNS['Lab Results']), converted


def _vitals_from_text(text: str, when) -> pd.DataFrame | None:
    # First parse table-style home BP logs (date/time, BP, pulse), preserving every reading.
    rows = []
    for line in text.splitlines():
        m = re.search(r'(?P<date>' + _DATE + r')\s+(?:(?P<time>\d{1,2}:\d{2})\s+)?(?P<bp>\d{2,3}\s*/\s*\d{2,3})(?:\s+(?P<pulse>\d{2,3}))?', line)
        if not m: continue
        dt = parse_date(m.group('date'))
        if dt is None: continue
        sbp, dbp = [float(x) for x in re.findall(r'\d{2,3}', m.group('bp'))]
        row = {'Date': dt, 'Systolic BP': sbp, 'Diastolic BP': dbp}
        if m.group('pulse'): row['Resting HR'] = float(m.group('pulse'))
        rows.append(row)
    if rows:
        return pd.DataFrame(rows).reindex(columns=SHEET_COLUMNS['Vitals Daily'])
    low = text.lower()
    row = {'Date': when}
    m = re.search(r'(?:blood pressure|\bbp\b)\D{0,20}(\d{2,3})\s*/\s*(\d{2,3})', low)
    if m:
        row['Systolic BP'], row['Diastolic BP'] = float(m.group(1)), float(m.group(2))
    for col, pat in (('Resting HR', r'(?:resting heart rate|heart rate|pulse)\D{0,12}(\d{2,3})\b'),
                     ('BMI', r'\bbmi\D{0,10}(\d{2}(?:\.\d)?)'),
                     ('SpO2 %', r'(?:spo2|oxygen saturation)\D{0,12}(\d{2,3})\s*%'),
                     ('Respiratory Rate', r'respiratory rate\D{0,12}(\d{1,2})\b')):
        m = re.search(pat, low)
        if m: row[col] = float(m.group(1))
    m = re.search(r'\bweight\D{0,12}(\d{2,3}(?:\.\d)?)\s*(kg|lbs?|pounds)\b', low)
    if m:
        w = float(m.group(1))
        row['Weight kg'] = round(w / 2.2046, 1) if m.group(2).startswith(('lb', 'pound')) else w
    m = re.search(r'\btemp(?:erature)?\D{0,12}(\d{2,3}(?:\.\d)?)\s*°?\s*([cf])\b', low)
    if m:
        t = float(m.group(1))
        row['Temp C'] = round((t - 32) / 1.8, 1) if m.group(2) == 'f' else t
    if len(row) == 1: return None
    return pd.DataFrame([row]).reindex(columns=[c for c in SHEET_COLUMNS['Vitals Daily'] if c in row])


def _wearable_from_text(text: str, when) -> pd.DataFrame | None:
    """Extract wearable values, preserving dates when OCR/text contains one measurement per line."""
    patterns = [('Steps', r'(?:steps|step count|average steps(?:/day| per day)?)\D{0,20}(\d[\d,]{0,6})'),
                ('Sleep Hours', r'(?:sleep(?: duration| avg)?|sleep hours)\D{0,20}(\d{1,2}(?:\.\d)?)\s*(?:hours?|h)?'),
                ('Active Minutes', r'(?:active minutes|activity minutes)\D{0,20}(\d{1,4})'),
                ('Resting HR', r'(?:resting hr|resting heart rate)\D{0,20}(\d{2,3})')]
    rows = []
    for line in text.splitlines():
        date_match = re.search(_DATE, line, re.I)
        dt = parse_date(date_match.group(1)) if date_match else when
        row = {'Date': dt if dt is not None else pd.NaT}
        low = line.lower().replace('o', '0') if re.search(r'\d+h[oO0]?\d+min', line, re.I) else line.lower()
        # OCR sleep duration forms such as 7h24min, 7 h 24 min, and 8h06.
        sleep = re.search(r'\b(\d{1,2})\s*h\s*(\d{1,3})\s*(?:min|m)?\b', low, re.I)
        if sleep:
            row['Sleep Hours'] = round(int(sleep.group(1)) + int(sleep.group(2))/60, 2)
        for col, pattern in patterns:
            if col == 'Sleep Hours' and 'Sleep Hours' in row:
                continue
            m = re.search(pattern, low, re.I)
            if m:
                val = float(m.group(1).replace(',', ''))
                if col == 'Sleep Hours' and re.search(r'\b(min|mins|minutes)\b', low[m.end():m.end()+12]):
                    val /= 60
                row[col] = val
        if len(row) > 1:
            rows.append(row)
    if rows:
        df = pd.DataFrame(rows)
        # Keep dates separate; only consolidate multiple same-day OCR fragments.
        value_cols = [c for c in df.columns if c != 'Date']
        df = df.groupby('Date', dropna=False, as_index=False)[value_cols].mean().round(2)
        return df.reindex(columns=SHEET_COLUMNS['Wearable Daily'])
    # Undated single-summary text fallback.
    low = text.lower()
    row = {'Date': when}
    for col, pattern in patterns:
        m = re.search(pattern, low, re.I)
        if m:
            val = float(m.group(1).replace(',', ''))
            if col == 'Sleep Hours' and re.search(r'\b(min|mins|minutes)\b', low[m.end():m.end()+12]):
                val /= 60
            row[col] = val
    if len(row) == 1:
        return None
    return pd.DataFrame([row]).reindex(columns=SHEET_COLUMNS['Wearable Daily'])


def _cycles_from_text(text: str) -> pd.DataFrame | None:
    rows = []
    # Supports common plain-text cycle log rows: YYYY-MM-DD, cycle length, bleed days, symptoms.
    for line in text.splitlines():
        m = re.search(r'(?P<date>' + _DATE + r')\s+(?P<len>\d{2,3})\s*(?:days?)?\s+(?P<bleed>\d{1,2})\s*(?:days?)?(?:\s+(?P<sym>[^|,;]+))?', line, re.I)
        if not m: continue
        dt = parse_date(m.group('date'))
        length, bleed = int(m.group('len')), int(m.group('bleed'))
        if dt is None or not 10 <= length <= 120 or not 1 <= bleed <= 20: continue
        rows.append({'Cycle': len(rows)+1, 'Start Date': dt, 'Cycle Length': length, 'Bleeding Days': bleed,
                    'Symptoms': (m.group('sym') or '').strip(), 'Severity': ''})
    return pd.DataFrame(rows, columns=SHEET_COLUMNS['Women Health']) if rows else None


_CONTEXT_HEADINGS = {
    'medications': {'medication', 'medications', 'current medications', 'medication list', 'medication history', 'medicines', 'drugs', 'treatment'},
    'history': {'diagnoses', 'diagnosis', 'problem list', 'medical history', 'past medical history', 'conditions', 'findings', 'history'},
    'notes': {'medical summary', 'summary', 'clinical notes', 'encounters and notes', 'encounter notes', 'assessment', 'plan', 'assessment and plan', 'impression', 'notes'},
}

def _context_sections(text):
    sections, current = {}, None
    heading_set = {h for values in _CONTEXT_HEADINGS.values() for h in values}
    for line in text.splitlines():
        clean = line.strip().strip(':').strip()
        key = clean.lower()
        if key in heading_set:
            current = next(k for k, values in _CONTEXT_HEADINGS.items() if key in values)
            sections.setdefault(current, [])
            continue
        # A new non-medication section must close the previous section. Otherwise a trailing
        # paragraph (or the next table's contents) can be misclassified as another medication.
        if key in {'vitals', 'vital signs', 'patient details', 'patient information', 'demographics',
                   'laboratory results', 'lab results', 'test results', 'allergies'}:
            current = 'history' if key == 'allergies' else None
            if current == 'history': sections.setdefault(current, [])
            continue
        # DOCX tables often have a header row followed by data rows; the row text is cell-separated.
        compact = _norm(clean)
        if ('medication' in compact or 'medicine' in compact or 'drug' in compact) and any(x in compact for x in ('dose', 'frequency', 'route')):
            current = 'medications'; sections.setdefault(current, []); continue
        if any(x in compact for x in ('diagnosis', 'condition', 'finding')) and any(x in compact for x in ('date', 'status', 'onset')):
            current = 'history'; sections.setdefault(current, []); continue
        # Label/value lines in clinical summaries are common in DOCX tables and text reports.
        m = re.match(r'^(medications?|medication list|current medications|diagnosis|diagnoses|condition|medical history|past medical history|summary|assessment|plan|clinical notes?)\s*[:\-]\s*(.+)$', clean, re.I)
        if m:
            label = m.group(1).lower()
            kind = 'medications' if label.startswith('med') else 'history' if label.startswith(('diagn', 'condition', 'medical history', 'past medical')) else 'notes'
            sections.setdefault(kind, []).append(m.group(2).strip())
            current = None
            continue
        if current and clean:
            sections[current].append(clean)
    return sections

def _context_sheets(text, when):
    sheets = {}
    sections = _context_sections(text)
    meds = []
    for line in sections.get('medications', []):
        line = re.sub(r'^[\s*•\-\d.)]+', '', line).strip()
        if not line or re.search(r'\b(medication|drug)\b.*\b(dose|frequency|route)\b', line, re.I): continue
        # Preserve the written medication and dose; parse common structured fields if present.
        m = re.search(r'(?P<name>[A-Za-z][A-Za-z0-9 -]+?)\s+(?P<dose>\d+(?:\.\d+)?\s*(?:mg|mcg|ug|g|ml|units?)(?:\s*/\s*[^,;]+)?)', line, re.I)
        name = m.group('name').strip() if m else re.split(r'[,;|]', line)[0].strip()
        norm_name = _norm(name)
        if (not re.search(r'[A-Za-z]{2,}', name) or norm_name in {'vitals', 'medication', 'medications', 'medicine', 'drug', 'drugs', 'treatment'}
                or any(term in norm_name for term in ('blood pressure', 'systolic', 'diastolic', 'pulse', 'weight', 'vitals'))
                or re.match(r'^/?\d{2,3}\s', name)):
            continue
        dose = m.group('dose').strip() if m else ''
        freq = re.search(r'\b(once|twice|three times|daily|nightly|every morning|every evening|weekly|monthly|as needed|prn|bid|tid|qid|qd|q\d+h|every \d+ hours?)\b', line, re.I)
        route = re.search(r'\b(oral|by mouth|topical|inhaled|injection|subcutaneous|intravenous|iv)\b', line, re.I)
        start = re.search(r'(?:started|start|since|from)\s*[: ]?\s*(' + _DATE + r')', line, re.I)
        end = re.search(r'(?:stopped|end|until|to)\s*[: ]?\s*(' + _DATE + r')', line, re.I)
        status = 'Discontinued' if re.search(r'discontinued|stopped|ceased', line, re.I) else 'Active'
        meds.append({'Medication ID': f'MED-{len(meds)+1:02d}', 'Medication': name, 'Dose': dose,
                     'Frequency': freq.group(1) if freq else '', 'Route': route.group(1) if route else '',
                     'Start Date': parse_date(start.group(1)) if start else pd.NaT,
                     'End Date': parse_date(end.group(1)) if end else pd.NaT, 'Status': status,
                     'Indication': '', 'Tolerance / Adverse Effect': '', 'Change Rationale': line})
    if meds: sheets['Medication History'] = pd.DataFrame(meds, columns=SHEET_COLUMNS['Medication History'])
    history = []
    for line in sections.get('history', []):
        line = re.sub(r'^[\s*•\-\d.)]+', '', line).strip()
        if not line: continue
        dm = re.search(_DATE, line, re.I)
        dt = parse_date(dm.group(1)) if dm else when
        event = re.sub(_DATE, '', line, count=1, flags=re.I).strip(' -–—,;:()') if dm else line
        status = 'Resolved' if re.search(r'resolved|past|previous|history of', line, re.I) else 'Active'
        history.append({'Date': dt if dt is not None else pd.NaT, 'Encounter / Type': 'Medical history',
                       'Finding / Event': event, 'Status': status, 'Notes': line})
    if history: sheets['Medical History'] = pd.DataFrame(history, columns=SHEET_COLUMNS['Medical History'])
    notes = sections.get('notes', [])
    if notes:
        sheets['Encounters & Notes'] = pd.DataFrame([{'Date': when if when is not None else pd.NaT,
            'Encounter': 'Medical summary', 'Clinical Note': '\n'.join(notes)}], columns=SHEET_COLUMNS['Encounters & Notes'])
    return sheets


def read_report_text(text: str, kind: str = 'report') -> Extraction:
    ex = Extraction(kind=kind)
    when = _report_date(text)
    prof = _profile_from_text(text)
    if prof is not None:
        ex.sheets['Patient Profile'] = prof
    ids = {m.group(1).strip() for m in re.finditer(r'(?:patient\s*(?:id|identifier|no\.?|number|#)|^[ \t]*id)\s*[:#]?\s*([A-Za-z0-9][A-Za-z0-9_-]{1,30})', text, re.I | re.M)}
    if len(ids) > 1:
        ex.identity_conflict = 'The document contains multiple distinct Patient IDs: ' + ', '.join(sorted(ids))
    # Preserve extracted values for review even when no measurement date is available.
    # Extraction.readings counts only dated rows, so undated content is stored as a document,
    # not mixed into the patient's time-series analysis or risk inputs.
    labs, ex.converted = _labs_from_text(text, when if when is not None else pd.NaT)
    if len(labs): ex.sheets['Lab Results'] = labs
    vitals = _vitals_from_text(text, when if when is not None else pd.NaT)
    if vitals is not None: ex.sheets['Vitals Daily'] = vitals
    cycles = _cycles_from_text(text)
    if cycles is not None: ex.sheets['Women Health'] = cycles
    wearable = _wearable_from_text(text, when if when is not None else pd.NaT)
    if wearable is not None: ex.sheets['Wearable Daily'] = wearable
    for sheet, frame in _context_sheets(text, when).items():
        ex.sheets[sheet] = frame
    has_extracted_values = any(
        name in READING_SHEETS and frame is not None and not frame.empty
        for name, frame in ex.sheets.items()
    )
    if not has_extracted_values:
        ex.note = 'No health values found; stored only.'
    elif when is None or ex.readings == 0:
        ex.note = 'Health values extracted, but no measurement date was found; dates left unknown.'
    return ex


def pdf_text(raw: bytes) -> str:
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(raw))
    pages = []
    for page in reader.pages[:30]:
        try: pages.append(page.extract_text(extraction_mode='layout') or '')
        except TypeError: pages.append(page.extract_text() or '')
    text = '\n'.join(pages)
    if text.strip(): return text
    # Scanned PDFs: render pages with PyMuPDF (optional but installed through requirements) and OCR.
    try:
        import fitz
        import pytesseract
        from PIL import Image
        _configure_tesseract()
        doc = fitz.open(stream=raw, filetype='pdf')
        ocr_pages = []
        for page in doc[:30]:
            pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), alpha=False)
            image = Image.open(io.BytesIO(pix.tobytes('png'))).convert('RGB')
            ocr_pages.append(pytesseract.image_to_string(image, config='--psm 6'))
        return '\n'.join(ocr_pages)
    except Exception:
        return ''


def pdf_ocr_text(raw: bytes) -> str:
    """OCR PDF pages when text extraction is poor; return empty if OCR is unavailable."""
    try:
        import fitz
        import pytesseract
        from PIL import Image
        _configure_tesseract()
        doc = fitz.open(stream=raw, filetype='pdf')
        pages = []
        for page in doc[:30]:
            pix = page.get_pixmap(matrix=fitz.Matrix(2.2, 2.2), alpha=False)
            img = Image.open(io.BytesIO(pix.tobytes('png'))).convert('L')
            img = img.point(lambda x: 255 if x > 165 else 0)
            pages.append(pytesseract.image_to_string(img, config='--psm 6'))
        return '\n'.join(pages)
    except Exception:
        return ''


def docx_text(raw: bytes) -> str:
    """Text of a Word document, paragraph by paragraph and table row by table row (no extra library needed)."""
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        xml = z.read('word/document.xml').decode('utf-8', 'ignore')
    # A table row is one line (its cells separated by spaces), so a test and its result stay together.
    xml = re.sub(r'<w:tr[ >].*?</w:tr>', lambda m: re.sub(r'</w:p>', ' ', m.group(0)).replace('</w:tc>', '   ') + '\n', xml, flags=re.S)
    xml = re.sub(r'</w:p>', '\n', xml)
    xml = re.sub(r'<w:tab/>', '  ', xml)
    return re.sub(r'<[^>]+>', '', xml).replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>')


def _configure_tesseract():
    import shutil
    import pytesseract
    if shutil.which('tesseract'):
        return
    # Windows default installation path, used when the installer did not update PATH.
    candidate = r'C:\Program Files\Tesseract-OCR\tesseract.exe'
    if Path(candidate).exists(): pytesseract.pytesseract.tesseract_cmd = candidate


def ocr_available() -> bool:
    try:
        import pytesseract
        _configure_tesseract()
        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def image_text(raw: bytes) -> str | None:
    if not ocr_available(): return None
    import pytesseract
    from PIL import Image, ImageEnhance, ImageOps
    image = Image.open(io.BytesIO(raw)).convert('RGB')
    gray = ImageOps.grayscale(image)
    gray = ImageEnhance.Contrast(gray).enhance(1.35)
    if max(gray.size) < 1800:
        scale = min(2.0, 1800 / max(gray.size))
        gray = gray.resize((int(gray.width * scale), int(gray.height * scale)))
    # PSM 6 is best for most lab tables; PSM 11 is a fallback for sparse layouts.
    primary = pytesseract.image_to_string(gray, config='--psm 6')
    if len(primary.strip()) >= 40:
        return primary.strip()
    return pytesseract.image_to_string(gray, config='--psm 11').strip()


def image_text_sparse(raw: bytes) -> str | None:
    """Alternate sparse-layout OCR mode, used only if normal image extraction finds no readings."""
    if not ocr_available(): return None
    import pytesseract
    from PIL import Image, ImageOps
    image = ImageOps.grayscale(Image.open(io.BytesIO(raw)).convert('RGB'))
    if max(image.size) < 1800:
        scale = min(2.0, 1800 / max(image.size))
        image = image.resize((int(image.width * scale), int(image.height * scale)))
    return pytesseract.image_to_string(image, config='--psm 11').strip()


# ---------------------------------------------------------------- entry point
def extract(filename: str, raw: bytes) -> Extraction:
    """Read one uploaded document. Never raises for unreadable content: the note says what happened."""
    ext = ('.' + filename.rsplit('.', 1)[-1].lower()) if '.' in filename else ''
    try:
        if ext in ('.xlsx', '.xlsm'):
            ex = read_workbook(raw)
        elif ext == '.csv':
            ex = read_csv(raw)
        elif ext == '.pdf':
            text = pdf_text(raw)
            ex = read_report_text(text) if text.strip() else Extraction(
                kind='report', note='No readable text (scanned PDF); stored only.')
            if ex.readings == 0 and ocr_available():
                ocr_text = pdf_ocr_text(raw)
                if ocr_text.strip():
                    ocr_ex = read_report_text(ocr_text, kind='report')
                    if ocr_ex.readings > ex.readings or (not ex.sheets and ocr_ex.sheets):
                        ex = ocr_ex
        elif ext == '.docx':
            ex = read_report_text(docx_text(raw))
        elif ext == '.txt':
            ex = read_report_text(raw.decode('utf-8', 'ignore'))
        elif ext in ('.png', '.jpg', '.jpeg'):
            text = image_text(raw)
            ex = read_report_text(text, kind='image') if text else Extraction(
                kind='image', note='Photo stored only (OCR not installed).')
            if ex.readings == 0 and ocr_available():
                alt_text = image_text_sparse(raw)
                if alt_text:
                    alt_ex = read_report_text(alt_text, kind='image')
                    if alt_ex.readings > ex.readings or (not ex.sheets and alt_ex.sheets):
                        ex = alt_ex
        else:
            return Extraction(note='Stored only.')
    except Exception as error:                              # a damaged or unusual file: keep it, explain why
        return Extraction(kind='other', note=f'The file could not be read ({type(error).__name__}).')
    if not ex.note:
        ex.note = describe(ex)
    return ex


def describe(ex: Extraction) -> str:
    """'9 lab results and 1 vitals reading found (4 converted from mmol/L, umol/L...)'."""
    parts = []
    names = {'Lab Results': ('lab result', 'lab results'), 'Vitals Daily': ('vitals day', 'vitals days'),
             'Wearable Daily': ('activity/sleep day', 'activity/sleep days'), 'Women Health': ('cycle', 'cycles'),
             'Habits Weekly': ('habits week', 'habits weeks'), 'Symptoms Timeline': ('symptom entry', 'symptom entries'),
             'Medical History': ('medical history item', 'medical history items'),
             'Medication History': ('medication', 'medications'),
             'Encounters & Notes': ('clinical note', 'clinical notes')}
    for sheet, (one, many) in names.items():
        n = len(ex.sheets.get(sheet, ()))
        if n:
            parts.append(f'{n} {one if n == 1 else many}')
    if not parts:
        return 'No health values found; stored only.'
    return ', '.join(parts) + '.'
