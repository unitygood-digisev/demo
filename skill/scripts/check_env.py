"""Check that the libraries 溯稿 needs are present in this environment."""

import importlib
import sys

NEEDED = {"docx": "python-docx", "openpyxl": "openpyxl", "pdfplumber": "pdfplumber"}
missing = []
for module, package in NEEDED.items():
    try:
        importlib.import_module(module)
    except ImportError:
        missing.append(package)
print(f"Python {sys.version.split()[0]}")
if missing:
    print("缺少套件：" + "、".join(missing))
    print("請執行：pip install " + " ".join(missing))
    print("（沒有 pdfplumber 時仍可處理 docx／xlsx／md／txt，只是不能讀 PDF）")
    sys.exit(1)
print("環境正常：python-docx、openpyxl、pdfplumber 皆已安裝")
