"""
PDF Page Box Fixer

Automatically sets correct TrimBox, BleedBox, and MediaBox for PDFs with crop marks.
Replicates Adobe Acrobat's "Derive page geometry boxes from crop marks" functionality.

The CSS page sizes include crop marks (1 inch total, 0.5 inch per side).
The original/trim size = CSS size - 1 inch (both width and height).

Usage Examples:
    The function works with all PDF sizes defined in the CSS files:
    
    - Second Letter: CSS 9.5in x 12in → Trim 8.5in x 11in
    - Fourth Letter: CSS 9.5in x 15in → Trim 8.5in x 14in
    - Third/Fifth Letter: CSS 6in x 8in → Trim 5in x 7in
    - First/Second Envelope: CSS 13in x 10in → Trim 12in x 9in
    - Third/Fifth Envelope: CSS 8.25in x 6.25in → Trim 7.25in x 5.25in
    - Fourth Envelope: CSS 10.5in x 5.125in → Trim 9.5in x 4.125in
    - PDF/Rebuttals: CSS 9.2677in x 12.6929in → Trim 8.2677in x 11.6929in
    
    The function automatically calculates the trim box based on the media box size,
    so it works with any PDF size without hardcoding specific dimensions.
"""

import io
import logging
from typing import Optional, Tuple
from decimal import Decimal, ROUND_HALF_UP

try:
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import RectangleObject
except ImportError:
    try:
        from PyPDF2 import PdfReader, PdfWriter
        from PyPDF2.generic import RectangleObject
    except ImportError:
        raise ImportError(
            "pypdf or PyPDF2 is required. Install with: pip install pypdf"
        )

logger = logging.getLogger(__name__)

# Constants in points (1 inch = 72 points)
INCH_TO_POINTS = 72.0

# Crop mark size: CSS sizes include 1 inch total for crop marks (0.5 inch per side)
# Original size = CSS size - 1 inch (both width and height)
CROP_MARK_TOTAL_INCHES = 1.0
CROP_MARK_TOTAL_POINTS = CROP_MARK_TOTAL_INCHES * INCH_TO_POINTS  # 72 points

# Bleed in points (0.5in = 36 points)
BLEED_POINTS = 0.5 * INCH_TO_POINTS  # 36 points

# Crop mark offset from edge (0.08in = 5.76 points)
CROP_OFFSET_POINTS = 0.08 * INCH_TO_POINTS  # 5.76 points


def points_to_float(value) -> float:
    """Convert various numeric types to float."""
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, Decimal):
        return float(value)
    if hasattr(value, '__float__'):
        return float(value)
    return float(str(value))


def calculate_page_boxes_from_crop_marks(
    media_width: float,
    media_height: float,
    crop_offset: float = CROP_OFFSET_POINTS,
) -> Tuple[RectangleObject, RectangleObject, RectangleObject]:
    """
    Calculate TrimBox, BleedBox, and MediaBox based on crop mark positions.
    
    The CSS page sizes include crop marks (1 inch total, 0.5 inch per side).
    The original/trim size = CSS size - 1 inch (both width and height).
    
    Args:
        media_width: Width of the MediaBox in points (includes crop marks)
        media_height: Height of the MediaBox in points (includes crop marks)
        crop_offset: Distance from edge to crop mark inner corner in points
    
    Returns:
        Tuple of (TrimBox, BleedBox, MediaBox) as RectangleObject instances
    """
    # Calculate TrimBox size: original size = CSS size - 1 inch (both width and height)
    # The media box includes crop marks, so trim box is media box minus crop mark size
    trim_width = media_width - CROP_MARK_TOTAL_POINTS
    trim_height = media_height - CROP_MARK_TOTAL_POINTS
    
    # Ensure trim dimensions are positive
    if trim_width <= 0 or trim_height <= 0:
        logger.warning(
            f"Media box too small for crop marks: {media_width}x{media_height} points. "
            f"Using media box as trim box."
        )
        trim_width = media_width
        trim_height = media_height
    
    # Center the TrimBox within the MediaBox
    # Crop marks are 0.5 inch (36 points) on each side
    trim_x = CROP_MARK_TOTAL_POINTS / 2  # 0.5 inch from left
    trim_y = CROP_MARK_TOTAL_POINTS / 2  # 0.5 inch from bottom
    
    # Ensure TrimBox is within MediaBox bounds
    trim_x = max(0, trim_x)
    trim_y = max(0, trim_y)
    trim_width = min(trim_width, media_width - trim_x)
    trim_height = min(trim_height, media_height - trim_y)
    
    # Create TrimBox (area inside crop marks = original size)
    trim_box = RectangleObject([
        trim_x,
        trim_y,
        trim_x + trim_width,
        trim_y + trim_height
    ])
    
    # Create BleedBox (TrimBox + bleed on all sides)
    bleed_box = RectangleObject([
        max(0, trim_x - BLEED_POINTS),
        max(0, trim_y - BLEED_POINTS),
        min(media_width, trim_x + trim_width + BLEED_POINTS),
        min(media_height, trim_y + trim_height + BLEED_POINTS)
    ])
    
    # Create MediaBox (full page size including crop marks)
    media_box = RectangleObject([
        0,
        0,
        media_width,
        media_height
    ])
    
    return trim_box, bleed_box, media_box


def fix_pdf_page_boxes(pdf_bytes: bytes) -> bytes:
    """
    Fix page boxes (TrimBox, BleedBox, MediaBox) for a PDF.
    
    Args:
        pdf_bytes: PDF file as bytes
    
    Returns:
        Fixed PDF as bytes
    """
    try:
        # Read PDF
        pdf_reader = PdfReader(io.BytesIO(pdf_bytes))
        pdf_writer = PdfWriter()
        
        # Process each page
        for page_num, page in enumerate(pdf_reader.pages):
            # Get current MediaBox
            media_box = page.mediabox
            media_width = points_to_float(media_box.width)
            media_height = points_to_float(media_box.height)
            
            # Calculate page boxes based on crop marks
            trim_box, bleed_box, new_media_box = calculate_page_boxes_from_crop_marks(
                media_width,
                media_height
            )
            
            # Set the page boxes
            # MediaBox: Full page size including crop marks
            page.mediabox = new_media_box
            
            # TrimBox: Original content area inside crop marks (CSS size - 1 inch)
            page.trimbox = trim_box
            
            # BleedBox: TrimBox + bleed area
            page.bleedbox = bleed_box
            
            # CropBox: Should be MediaBox (full page) so crop marks remain visible
            # DO NOT set CropBox to TrimBox - that would hide the crop marks!
            page.cropbox = new_media_box
            
            # ArtBox: Usually same as TrimBox for artwork area
            page.artbox = trim_box
            
            # Add page to writer
            pdf_writer.add_page(page)
            
            logger.debug(
                f"Page {page_num + 1}: "
                f"MediaBox={new_media_box}, "
                f"TrimBox={trim_box}, "
                f"BleedBox={bleed_box}"
            )
        
        # Write to bytes
        output_buffer = io.BytesIO()
        pdf_writer.write(output_buffer)
        output_buffer.seek(0)
        
        return output_buffer.read()
        
    except Exception as e:
        logger.error(f"Error fixing PDF page boxes: {str(e)}")
        raise


def fix_pdf_file(input_path: str, output_path: str) -> bool:
    """
    Fix page boxes for a PDF file.
    
    Args:
        input_path: Path to input PDF file
        output_path: Path to output PDF file
    
    Returns:
        True if successful, False otherwise
    """
    try:
        with open(input_path, 'rb') as f:
            pdf_bytes = f.read()
        
        fixed_pdf_bytes = fix_pdf_page_boxes(pdf_bytes)
        
        with open(output_path, 'wb') as f:
            f.write(fixed_pdf_bytes)
        
        logger.info(f"Fixed PDF: {input_path} -> {output_path}")
        return True
        
    except Exception as e:
        logger.error(f"Error fixing PDF file {input_path}: {str(e)}")
        return False

