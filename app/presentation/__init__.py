"""Phase 3C: Guvenli Sunum Modu, misafir oturum yonetimi ve saf-Python ISO-18004 QR kod uretimi."""
from .manager import PresentationError, PresentationManager
from .qrcode_gen import encode_qr_matrix, qr_svg

__all__ = ["PresentationError", "PresentationManager", "encode_qr_matrix", "qr_svg"]
