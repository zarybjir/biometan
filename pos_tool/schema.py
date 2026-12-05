"""Sheet layout of the Biomethane Register workbook.

Column names are taken 1:1 from the workbook header row (including the original
spelling, e.g. "Total emmissions" or "low ILUC risk " with a trailing space).
The store reads headers dynamically; the definitions below only add types,
required columns and formula columns.
"""
from __future__ import annotations

from dataclasses import dataclass, field

TEXT = "text"
INT = "int"
NUMBER = "number"
DATE = "date"          # calendar date (dd.mm.yyyy)
DATETIME = "datetime"  # date with time (gas day 6:00)
MONTH = "month"        # stored as 1st day of month
BOOL_TEXT = "yesno"     # "yes"/"no" stored as text

CONTRACTS = "Contracts"
TRANCHES = "Tranches"
POS = "PoS"


class C:
    """Contracts columns."""
    ID = "Id"
    NUMBER = "Contract_Number"
    CP_NUMBER = "Counterparty_Contract_Number"
    ENTITY = "Entity"
    COUNTERPARTY = "Counterparty"
    POSITION = "Entity_Position"
    DEAL_DATE = "Deal_Date"
    DELIVERY_POINT = "Delivery_Point"
    START = "Start_Date"
    END = "End_Date"
    CONTRACT = "Contract"
    MIN_VOLUME = "Min_Volume"
    MAX_VOLUME = "Max_Volume"
    EMISSION_SAVINGS = "Emission Savings"
    CI_MIN = "CI_Min"
    CI_MAX = "CI_Max"
    CI_BASE = "CI_Base"
    PRICE_BASE = "Price_Base"
    PRICE_STEP = "Price_Step"
    PREVIOUS = "Previous_Contract"
    FOLLOWING = "Following_Contract"
    COMMENT = "Comment"
    PAYMENT_TERMS = "Payment_Terms"


class T:
    """Tranches columns."""
    ID = "Id"
    CONTRACT = "Contract number"
    NUMBER = "Tranche number"
    DELIVERY_DATE = "Delivery date"
    DELIVERY_MONTH = "Delivery month (mass balance)"
    SUPPLIER = "Supplier"
    RECIPIENT = "Recipient"
    QUANTITY = "Quantity HHV [MWh]"
    CI = "Total emmissions"
    UNIT_PRICE = "Unit price [EUR/MWh]"
    VALUE = "Value [EUR]"
    INVOICE = "Invoice number"
    ACCOUNTING_MONTH = "Accounting month"
    PRELIMINARY = "Preliminary"
    # optional link columns (used when present in the workbook)
    POSITION = "Position"            # Buy / Sell
    SOURCE = "Source"                # tranche(s) the PoS came from: "<contract>#<tranche>;..."
    DESTINATION = "Destination"      # tranche(s) the PoS were sent to


class P:
    """PoS columns (one row = one feedstock line of a PoS)."""
    NUMBER = "PoS_Number"
    GO_BATCH = "GO Batch number"
    BATCH = "Batch"
    LINE = "Line"
    CONTRACT = "Contract_Number"
    TRANCHE = "Tranche number"
    DELIVERY_MONTH = "Delivery_Month"
    ISSUANCE = "Date_of_issuance"
    SUPPLIER = "Supplier"
    SUPPLIER_ADDRESS = "Supplier_Address"
    RECIPIENT = "Recipient"
    RECIPIENT_ADDRESS = "Recipient_Address"
    CERTIFICATE = "Certificate_Number"
    DISPATCH_ADDRESS = "Address_of_dispatch"
    RECEIPT_ADDRESS = "Address_of_receipt"
    DISPATCH_DATE = "Date_of_Dispatch/Production_Period"
    START_OF_OPERATION = "Date of start of operation"
    LHV = "Quantity LHV"
    HHV = "Quantity HHV"
    MJ = "Quantity MJ"
    COEFFICIENT = "HHV/LHV coefficient"
    FEEDSTOCK = "Feedstock"
    PRODUCTION_COUNTRY = "Production Country"
    ORIGIN_COUNTRY = "Country of Origin Feedstock"
    ART29 = "Fullfils Art 29 RED"
    WASTE = "waste/residue"
    ISCC_COMPLIANT = "ISCC compliant"
    LOW_ILUC = "low ILUC risk "
    DEFAULT_OR_CALCULATED = "Default/Calculated value used"
    DEFAULT_EMISSIONS = "Default emmissions used"
    EEC_METHOD = "Eec Default/Actual"
    EEC = "Eec"
    EL = "El"
    EP = "Ep"
    ETD_FEEDS = "Etd feeds"
    ETD_PROD = "Etd prod"
    ETD = "Etd"
    EU = "Eu"
    ESCA = "Esca"
    ECCS = "Eccs"
    ECCR = "Eccr"
    SN = "Sn"
    COMPRESSION = "Compression"
    CI = "Total emmissions"
    SUBSIDIES = "Incentives/subsidies"
    PREVIOUS = "Previous PoS"
    FOLLOWING = "Following PoS"
    FILTER = "filter"


@dataclass
class SheetDef:
    name: str
    key_columns: list[str]
    required: list[str]
    types: dict[str, str] = field(default_factory=dict)
    # column -> formula template; {col:<header>} is replaced by the column letter,
    # {row} by the Excel row number
    formulas: dict[str, str] = field(default_factory=dict)
    # columns that are never written back (formula helper columns etc.)
    read_only: list[str] = field(default_factory=list)

    def type_of(self, column: str) -> str:
        return self.types.get(column, TEXT)


CONTRACTS_DEF = SheetDef(
    name=CONTRACTS,
    key_columns=[C.NUMBER],
    required=[C.ID, C.NUMBER, C.ENTITY, C.COUNTERPARTY, C.POSITION, C.CI_BASE,
              C.PRICE_BASE, C.PRICE_STEP, C.FOLLOWING],
    types={
        C.ID: INT,
        C.DEAL_DATE: DATE, C.START: DATETIME, C.END: DATETIME,
        C.CONTRACT: NUMBER, C.MIN_VOLUME: NUMBER, C.MAX_VOLUME: NUMBER,
        C.EMISSION_SAVINGS: NUMBER, C.CI_MIN: NUMBER, C.CI_MAX: NUMBER,
        C.CI_BASE: NUMBER, C.PRICE_BASE: NUMBER, C.PRICE_STEP: NUMBER,
        "Brokerage": NUMBER, "Commodity_Price_FIX": NUMBER,
        "Commodity_Price_Index_Spread": NUMBER,
    },
)

TRANCHES_DEF = SheetDef(
    name=TRANCHES,
    key_columns=[T.CONTRACT, T.NUMBER],
    required=[T.ID, T.CONTRACT, T.NUMBER, T.DELIVERY_DATE, T.DELIVERY_MONTH, T.SUPPLIER,
              T.RECIPIENT, T.QUANTITY, T.CI, T.UNIT_PRICE, T.VALUE, T.PRELIMINARY],
    types={
        T.ID: INT, T.NUMBER: INT,
        T.DELIVERY_DATE: DATE, T.DELIVERY_MONTH: MONTH, T.ACCOUNTING_MONTH: MONTH,
        T.QUANTITY: NUMBER, T.CI: NUMBER, T.UNIT_PRICE: NUMBER, T.VALUE: NUMBER,
        T.PRELIMINARY: BOOL_TEXT,
        T.POSITION: TEXT, T.SOURCE: TEXT, T.DESTINATION: TEXT,
    },
    formulas={T.VALUE: "={col:" + T.UNIT_PRICE + "}{row}*{col:" + T.QUANTITY + "}{row}"},
)

_POS_NUMBERS = [P.LHV, P.HHV, P.MJ, P.COEFFICIENT, P.DEFAULT_EMISSIONS, P.EEC, P.EL, P.EP,
                P.ETD_FEEDS, P.ETD_PROD, P.ETD, P.EU, P.ESCA, P.ECCS, P.ECCR, P.SN,
                P.COMPRESSION, P.CI]

POS_DEF = SheetDef(
    name=POS,
    key_columns=[P.NUMBER, P.LINE],
    required=[P.NUMBER, P.LINE, P.CONTRACT, P.TRANCHE, P.DELIVERY_MONTH, P.ISSUANCE,
              P.SUPPLIER, P.RECIPIENT, P.HHV, P.LHV, P.FEEDSTOCK, P.CI, P.PREVIOUS,
              P.FOLLOWING],
    types={
        P.BATCH: INT, P.LINE: INT, P.TRANCHE: INT,
        P.DELIVERY_MONTH: MONTH, P.ISSUANCE: DATE, P.START_OF_OPERATION: DATE,
        **{name: NUMBER for name in _POS_NUMBERS},
    },
    read_only=[P.FILTER],
)

SHEETS = {d.name: d for d in (CONTRACTS_DEF, TRANCHES_DEF, POS_DEF)}

YES = "yes"
NO = "no"
BUY = "Buy"
SELL = "Sell"
