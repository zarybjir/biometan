"""Synthetic test database with the same sheet layout as the Biomethane Register."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import openpyxl

CONTRACT_HEADERS = [
    "Id", "Contract_Number", "Counterparty_Contract_Number", "Entity", "Counterparty",
    "Entity_Position", "Deal_Date", "Delivery_Point", "Start_Date", "End_Date", "Contract",
    "Min_Volume", "Max_Volume", "Emission Savings", "CI_Min", "CI_Max", "CI_Base", "Price_Base",
    "Price_Step", "Brokerage", "Broker", "Broker_ID", "Broker_Invoice_ID", "Commodity_Price_FIX",
    "Commodity_Price_Index", "Commodity_Price_Index_Spread", "Comment", "Previous_Contract",
    "Following_Contract", "Payment_Terms",
]
TRANCHE_HEADERS = [
    "Id", "Contract number", "Tranche number", "Delivery date", "Delivery month (mass balance)",
    "Supplier", "Recipient", "Quantity HHV [MWh]", "Total emmissions", "Unit price [EUR/MWh]",
    "Value [EUR]", "Invoice number", "Accounting month", "Preliminary", "Position", "Source", "Destination",
]
POS_HEADERS = [
    "PoS_Number", "GO Batch number", "Batch", "Line", "Contract_Number", "Tranche number",
    "Delivery_Month", "Date_of_issuance", "Supplier", "Supplier_Address", "Recipient",
    "Recipient_Address", "Certificate_Number", "Address_of_dispatch", "Address_of_receipt",
    "Date_of_Dispatch/Production_Period", "Date of start of operation", "Quantity LHV",
    "Quantity HHV", "Quantity MJ", "HHV/LHV coefficient", "Feedstock", "Production Country",
    "Country of Origin Feedstock", "Fullfils Art 29 RED", "waste/residue", "ISCC compliant",
    "low ILUC risk ", "Default/Calculated value used", "Default emmissions used",
    "Eec Default/Actual", "Eec", "El", "Ep", "Etd feeds", "Etd prod", "Etd", "Eu", "Esca", "Eccs",
    "Eccr", "Sn", "Compression", "Total emmissions", None, "Incentives/subsidies", "Previous PoS",
    "Following PoS", "filter",
]


def contract(number, entity, counterparty, position, following=None, base=140.0, step=0.7):
    row = dict.fromkeys(CONTRACT_HEADERS)
    row.update({"Contract_Number": number, "Entity": entity, "Counterparty": counterparty,
                "Entity_Position": position, "CI_Min": -105.0, "CI_Max": -80.0, "CI_Base": -100.0,
                "Price_Base": base, "Price_Step": step, "Following_Contract": following,
                "Start_Date": datetime(2026, 1, 1, 6), "End_Date": datetime(2027, 1, 1, 6)})
    return row


def pos_line(number, line, contract_no, tranche, hhv, feedstock, sn, esca, etd):
    row = dict.fromkeys(POS_HEADERS)
    row.update({
        "PoS_Number": number, "Batch": 1, "Line": line, "Contract_Number": contract_no,
        "Tranche number": tranche, "Delivery_Month": datetime(2026, 11, 1),
        "Date_of_issuance": datetime(2026, 11, 26), "Supplier": "Test Producer SIA",
        "Supplier_Address": "Farm road 1, LV-0001 Testville, Latvia", "Recipient": "Test Trading s.r.o.",
        "Recipient_Address": "Testovaci 1, 100 00 Praha, Czech Republic",
        "Certificate_Number": "EU-ISCC-Cert-TEST-0001", "Address_of_dispatch": "Farm road 1, LV-0001 Testville, Latvia",
        "Address_of_receipt": "CZ VTP", "Date_of_Dispatch/Production_Period": "1.10.2026-31.10.2026",
        "Date of start of operation": datetime(2025, 12, 1), "Quantity HHV": hhv,
        "Quantity LHV": round(hhv / 1.1, 3), "HHV/LHV coefficient": 1.1, "Feedstock": feedstock,
        "Production Country": "Latvia", "Country of Origin Feedstock": "Latvia",
        "Fullfils Art 29 RED": "No", "waste/residue": "yes", "ISCC compliant": "yes",
        "low ILUC risk ": "no", "Default/Calculated value used": "Calculated",
        "Default emmissions used": 0.0, "Eec Default/Actual": "Actual", "Eec": 0.0, "El": 0.0,
        "Ep": 10.5, "Etd feeds": etd, "Etd prod": 0.31, "Etd": 0.0, "Eu": 0.0, "Esca": esca,
        "Eccs": 0.0, "Eccr": 0.0, "Sn": sn, "Compression": 4.6, "Total emmissions": -72.84,
    })
    return row


def build(path: Path) -> Path:
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    sheets = {
        "Contracts": (CONTRACT_HEADERS, [
            {**contract("B-001", "CEECZ", "Test Producer SIA", "Buy", following="S-001", base=139.75), "Id": 1},
            {**contract("S-001", "CEECZ", "Test Customer GmbH", "Sell", base=150.0), "Id": 2},
        ]),
        "Tranches": (TRANCHE_HEADERS, [
            {"Id": 1, "Contract number": "B-001", "Tranche number": 1,
             "Delivery date": datetime(2026, 11, 26), "Delivery month (mass balance)": datetime(2026, 11, 1),
             "Supplier": "Test Producer SIA", "Recipient": "CEECZ", "Quantity HHV [MWh]": 1000.0,
             "Total emmissions": -72.84, "Unit price [EUR/MWh]": 131.56, "Preliminary": "no"},
            {"Id": 2, "Contract number": "S-001", "Tranche number": 1,
             "Delivery month (mass balance)": datetime(2026, 11, 1), "Supplier": "CEECZ",
             "Recipient": "Test Customer GmbH", "Quantity HHV [MWh]": 500.0, "Total emmissions": -90.0,
             "Unit price [EUR/MWh]": 143.0, "Preliminary": "yes"},
            {"Id": 3, "Contract number": "S-001", "Tranche number": 2,
             "Delivery month (mass balance)": datetime(2026, 12, 1), "Supplier": "CEECZ",
             "Recipient": "Test Customer GmbH", "Quantity HHV [MWh]": 500.0, "Total emmissions": -90.0,
             "Unit price [EUR/MWh]": 143.0, "Preliminary": "yes"},
        ]),
        "PoS": (POS_HEADERS, [
            pos_line("LV-TEST-001", 1, "B-001", 1, 800.0, "Manure", 0.8, 111.9, 1.57),
            pos_line("LV-TEST-001", 2, "B-001", 1, 200.0, "Unused feed/fodder from ley", 0.2, 0.0, 0.07),
        ]),
    }
    for name, (headers, rows) in sheets.items():
        ws = wb.create_sheet(name)
        ws.append(headers)
        for r, row in enumerate(rows, start=2):
            ws.append([row.get(h) if h else None for h in headers])
            if name == "Tranches":
                ws.cell(row=r, column=11).value = f"=J{r}*H{r}"
    wb.create_sheet("INFO").append(["PoS - Field", "PoS - Description"])
    wb.save(path)
    return path
