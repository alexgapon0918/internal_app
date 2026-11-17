document.addEventListener('DOMContentLoaded', function() {
    // Get all phone input fields
    const phoneFields = document.querySelectorAll('input[name*="phone"], .phone-field');
    
    phoneFields.forEach(function(field) {
        // Add event listeners for real-time validation and formatting
        field.addEventListener('input', formatPhoneNumber);
        field.addEventListener('blur', validatePhoneNumber);
        field.addEventListener('keypress', preventInvalidPhoneInput);
        field.addEventListener('paste', handlePhonePaste);
        
        // Add visual indicator for phone fields
        field.classList.add('phone-input');
        
        // Set placeholder
        field.placeholder = '+1 (XXX) XXX-XXXX';
    });
});

/**
 * Formats phone number as user types
 */
function formatPhoneNumber(event) {
    const field = event.target;
    let value = field.value;
    
    // Remove any existing error message
    removePhoneErrorMessage(field);
    
    // Remove all non-digit characters for processing
    let digits = value.replace(/\D/g, '');
    
    // Prevent first digit from being 1
    if (digits.length > 0 && digits[0] === '1') {
        digits = digits.substring(1);
    }
    
    // Limit to 10 digits (excluding country code)
    if (digits.length > 10) {
        digits = digits.substring(0, 10);
    }
    
    // Format the number
    let formatted = '+1';
    
    if (digits.length > 0) {
        formatted += ' (';
        formatted += digits.substring(0, 3);
        
        if (digits.length > 3) {
            formatted += ') ';
            formatted += digits.substring(3, 6);
            
            if (digits.length > 6) {
                formatted += '-';
                formatted += digits.substring(6, 10);
            }
        }
    }
    
    // Update the field value
    field.value = formatted;
    
    // Set cursor position
    const cursorPos = getCursorPosition(field, digits.length);
    setCursorPosition(field, cursorPos);
}

/**
 * Validates phone number on blur
 */
function validatePhoneNumber(event) {
    const field = event.target;
    const value = field.value;
    
    // Remove any existing error message
    removePhoneErrorMessage(field);
    
    // Skip validation if field is empty
    if (!value || value.trim() === '' || value === '+1') {
        return;
    }
    
    // Extract digits from formatted number
    const digits = value.replace(/\D/g, '');
    
    // Remove country code if present
    const phoneDigits = digits.startsWith('1') ? digits.substring(1) : digits;
    
    // Validate length
    if (phoneDigits.length !== 10) {
        showPhoneErrorMessage(field, 'Phone number must be exactly 10 digits.');
        return;
    }
    
    // Validate area code (cannot start with 1)
    if (phoneDigits[0] === '1') {
        showPhoneErrorMessage(field, 'Area code cannot start with 1.');
        return;
    }
    
    // Validate area code (cannot be 0)
    if (phoneDigits[0] === '0') {
        showPhoneErrorMessage(field, 'Area code cannot start with 0.');
        return;
    }
    
    // Mark as valid
    field.classList.add('phone-valid');
    field.classList.remove('phone-error');
}

/**
 * Prevents invalid characters from being typed
 */
function preventInvalidPhoneInput(event) {
    const key = event.key;
    const field = event.target;
    const value = field.value;
    const digits = value.replace(/\D/g, '');
    
    // Allow: backspace, delete, tab, escape, enter, and navigation keys
    if ([8, 9, 27, 13, 46, 37, 38, 39, 40].indexOf(event.keyCode) !== -1) {
        return;
    }
    
    // Only allow digits
    if (!/\d/.test(key)) {
        event.preventDefault();
        showPhoneTemporaryMessage(field, 'Only numbers are allowed.');
        return;
    }
    
    // Prevent input if already at 10 digits (excluding country code)
    const phoneDigits = digits.startsWith('1') ? digits.substring(1) : digits;
    if (phoneDigits.length >= 10) {
        event.preventDefault();
        showPhoneTemporaryMessage(field, 'Phone number is complete.');
        return;
    }
    
    // Prevent first digit from being 1
    if (phoneDigits.length === 0 && key === '1') {
        event.preventDefault();
        showPhoneTemporaryMessage(field, 'Area code cannot start with 1.');
        return;
    }
    
    // Prevent first digit from being 0
    if (phoneDigits.length === 0 && key === '0') {
        event.preventDefault();
        showPhoneTemporaryMessage(field, 'Area code cannot start with 0.');
        return;
    }
}

/**
 * Handles paste events for phone fields
 */
function handlePhonePaste(event) {
    event.preventDefault();
    
    const field = event.target;
    const pastedText = (event.clipboardData || window.clipboardData).getData('text');
    
    // Extract only digits from pasted text
    const digits = pastedText.replace(/\D/g, '');
    
    // Remove country code if present
    const phoneDigits = digits.startsWith('1') ? digits.substring(1) : digits;
    
    // Limit to 10 digits
    const limitedDigits = phoneDigits.substring(0, 10);
    
    // Format the number
    let formatted = '+1';
    if (limitedDigits.length > 0) {
        formatted += ' (';
        formatted += limitedDigits.substring(0, 3);
        
        if (limitedDigits.length > 3) {
            formatted += ') ';
            formatted += limitedDigits.substring(3, 6);
            
            if (limitedDigits.length > 6) {
                formatted += '-';
                formatted += limitedDigits.substring(6, 10);
            }
        }
    }
    
    field.value = formatted;
    
    // Trigger validation
    const inputEvent = new Event('input', { bubbles: true });
    field.dispatchEvent(inputEvent);
}

/**
 * Calculates cursor position for formatted phone number
 */
function getCursorPosition(field, digitCount) {
    const value = field.value;
    
    if (digitCount === 0) {
        return 3; // After "+1 "
    } else if (digitCount <= 3) {
        return 4 + digitCount; // After "+1 (" and digits
    } else if (digitCount <= 6) {
        return 6 + digitCount; // After "+1 (XXX) " and digits
    } else {
        return 7 + digitCount; // After "+1 (XXX) XXX-" and digits
    }
}

/**
 * Sets cursor position in input field
 */
function setCursorPosition(field, position) {
    field.setSelectionRange(position, position);
}

/**
 * Shows error message for phone validation
 */
function showPhoneErrorMessage(field, message) {
    // Remove any existing error message
    removePhoneErrorMessage(field);
    
    // Create error message element
    const errorDiv = document.createElement('div');
    errorDiv.className = 'phone-error-message';
    errorDiv.style.cssText = `
        color: #dc3545;
        font-size: 0.875rem;
        margin-top: 0.25rem;
        display: block;
    `;
    errorDiv.textContent = message;
    
    // Add error styling to field
    field.classList.add('phone-error');
    field.classList.remove('phone-valid');
    
    // Insert error message after the field
    field.parentNode.insertBefore(errorDiv, field.parentNode.lastChild);
}

/**
 * Shows temporary message for phone validation
 */
function showPhoneTemporaryMessage(field, message) {
    // Remove any existing temporary message
    removePhoneTemporaryMessage(field);
    
    // Create temporary message element
    const tempDiv = document.createElement('div');
    tempDiv.className = 'phone-temporary-message';
    tempDiv.style.cssText = `
        color: #856404;
        background-color: #fff3cd;
        border: 1px solid #ffeaa7;
        padding: 0.5rem;
        border-radius: 0.25rem;
        font-size: 0.875rem;
        margin-top: 0.25rem;
        position: absolute;
        z-index: 1000;
    `;
    tempDiv.textContent = message;
    
    // Insert temporary message after the field
    field.parentNode.insertBefore(tempDiv, field.nextSibling);
    
    // Remove after 3 seconds
    setTimeout(() => {
        if (tempDiv.parentNode) {
            tempDiv.parentNode.removeChild(tempDiv);
        }
    }, 3000);
}

/**
 * Removes phone error message
 */
function removePhoneErrorMessage(field) {
    const existingError = field.parentNode.querySelector('.phone-error-message');
    if (existingError) {
        existingError.parentNode.removeChild(existingError);
    }
    
    // Remove error styling
    field.classList.remove('phone-error');
}

/**
 * Removes phone temporary message
 */
function removePhoneTemporaryMessage(field) {
    const existingTemp = field.parentNode.querySelector('.phone-temporary-message');
    if (existingTemp) {
        existingTemp.parentNode.removeChild(existingTemp);
    }
}

/**
 * Form submission validation for phone fields
 */
document.addEventListener('submit', function(event) {
    const form = event.target;
    const phoneFields = form.querySelectorAll('.phone-input');
    let hasPhoneErrors = false;
    
    phoneFields.forEach(function(field) {
        if (field.value && field.value.trim() !== '' && field.value !== '+1') {
            // Trigger validation
            const blurEvent = new Event('blur', { bubbles: true });
            field.dispatchEvent(blurEvent);
            
            // Check if there's an error message
            const errorMessage = field.parentNode.querySelector('.phone-error-message');
            if (errorMessage) {
                hasPhoneErrors = true;
            }
        }
    });
    
    if (hasPhoneErrors) {
        event.preventDefault();
        alert('Please correct the phone number errors before submitting.');
    }
}); 