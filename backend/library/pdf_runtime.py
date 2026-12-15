"""Serialize native PyMuPDF operations shared by local background workers."""
from threading import RLock

PDF_LOCK = RLock()
