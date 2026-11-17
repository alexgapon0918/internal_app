"""
Utility functions for phone number formatting and validation.
"""

def format_phone_for_display(phone_number):
    """
    Convert phone number from compact format to display format.
    
    Args:
        phone_number (str): Phone number in compact format (+1XXXXXXXXXX)
    
    Returns:
        str: Phone number in display format (+1 (XXX) XXX-XXXX)
    """
    if not phone_number:
        return phone_number
    
    # Extract digits
    digits = ''.join(filter(str.isdigit, phone_number))
    
    # Remove country code if present
    if digits.startswith('1') and len(digits) > 10:
        digits = digits[1:]
    
    # Format for display
    if len(digits) == 10:
        return f"+1 ({digits[:3]}) {digits[3:6]}-{digits[6:]}"
    
    return phone_number


def format_phone_for_storage(phone_number):
    """
    Convert phone number from display format to compact format for storage.
    
    Args:
        phone_number (str): Phone number in display format (+1 (XXX) XXX-XXXX)
    
    Returns:
        str: Phone number in compact format (+1XXXXXXXXXX)
    """
    if not phone_number:
        return phone_number
    
    # Extract digits
    digits = ''.join(filter(str.isdigit, phone_number))
    
    # Remove country code if present
    if digits.startswith('1') and len(digits) > 10:
        digits = digits[1:]
    
    # Format for storage
    if len(digits) == 10:
        return f"+1{digits}"
    
    return phone_number


def validate_phone_number(phone_number):
    """
    Validate phone number format and rules.
    
    Args:
        phone_number (str): Phone number to validate
    
    Returns:
        tuple: (is_valid, error_message)
    """
    if not phone_number:
        return True, None
    
    # Extract digits
    digits = ''.join(filter(str.isdigit, phone_number))
    
    # Remove country code if present
    if digits.startswith('1') and len(digits) > 10:
        digits = digits[1:]
    
    # Validate length
    if len(digits) != 10:
        return False, "Phone number must be exactly 10 digits."
    
    # Validate area code (cannot start with 1 or 0)
    if digits[0] in ['0', '1']:
        return False, "Area code cannot start with 0 or 1."
    
    return True, None


def extract_phone_digits(phone_number):
    """
    Extract only digits from phone number, removing country code.
    
    Args:
        phone_number (str): Phone number in any format
    
    Returns:
        str: 10-digit phone number without country code
    """
    if not phone_number:
        return ""
    
    # Extract digits
    digits = ''.join(filter(str.isdigit, phone_number))
    
    # Remove country code if present
    if digits.startswith('1') and len(digits) > 10:
        digits = digits[1:]
    
    return digits[:10]  # Limit to 10 digits 