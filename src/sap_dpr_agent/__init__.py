"""Automated submission of the daily production report (DPR) into SAP.

Reads the DPR workbook that arrives by mail each morning, checks it, and types
the per-well production figures into the SAP DPR transaction through the SAP GUI
Scripting API.
"""

__version__ = "1.0.0"

__all__ = ["__version__"]
