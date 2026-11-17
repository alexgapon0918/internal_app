document.addEventListener('DOMContentLoaded', function() {
    // Get all numeric input fields
    const numericFields = document.querySelectorAll('input[type="number"], .numeric-field');
    
    numericFields.forEach(function(field) {
        // Add event listeners for real-time validation
        field.addEventListener('input', validateNumericInput);
        field.addEventListener('blur', validateNumericInput);
        field.addEventListener('keypress', preventNonNumeric);
        
        // Add visual indicator for numeric fields
        field.classList.add('numeric-input');
    });
    
    // Also handle any text inputs that should be numeric (like zip codes)
    // Exclude phone fields as they have their own validation
    const textNumericFields = document.querySelectorAll('input[name*="zip"]:not(.phone-field), input[name*="fico"]:not(.phone-field), input[name*="term"]:not(.phone-field), input[name*="rate"]:not(.phone-field), input[name*="balance"]:not(.phone-field), input[name*="payment"]:not(.phone-field), input[name*="amount"]:not(.phone-field), input[name*="value"]:not(.phone-field), input[name*="tax"]:not(.phone-field), input[name*="debt"]:not(.phone-field)');
    
    textNumericFields.forEach(function(field) {
        if (!field.type || field.type === 'text') {
            field.addEventListener('input', validateTextNumericInput);
            field.addEventListener('blur', validateTextNumericInput);
            field.addEventListener('keypress', preventNonNumeric);
            field.classList.add('numeric-input');
        }
    });
});

/**
 * Validates numeric input and shows/hides error messages
 */
function validateNumericInput(event) {
    const field = event.target;
    const value = field.value;
    
    // Remove any existing error message
    removeErrorMessage(field);
    
    // Skip validation if field is empty
    if (!value || value.trim() === '') {
        return;
    }
    
    // Check for non-numeric characters (excluding decimal point and minus sign)
    const numericRegex = /^-?\d*\.?\d*$/;
    if (!numericRegex.test(value)) {
        showErrorMessage(field, 'This field can only contain numbers, decimal points, and minus signs.');
        return;
    }
    
    // Check for multiple decimal points
    if ((value.match(/\./g) || []).length > 1) {
        showErrorMessage(field, 'This field can only have one decimal point.');
        return;
    }
    
    // Check for minus sign in wrong position
    if (value.indexOf('-') > 0 || (value.match(/-/g) || []).length > 1) {
        showErrorMessage(field, 'Minus sign can only be at the beginning of the number.');
        return;
    }
    
    // Field-specific validation
    validateFieldSpecificRules(field, value);
}

/**
 * Validates text fields that should contain numeric values
 */
function validateTextNumericInput(event) {
    const field = event.target;
    const value = field.value;
    
    // Remove any existing error message
    removeErrorMessage(field);
    
    // Skip validation if field is empty
    if (!value || value.trim() === '') {
        return;
    }
    
    // Remove any non-digit characters for validation
    const digitsOnly = value.replace(/\D/g, '');
    
    // Field-specific validation based on field name
    const fieldName = field.name.toLowerCase();
    
    if (fieldName.includes('zip')) {
        if (digitsOnly.length !== 5) {
            showErrorMessage(field, 'ZIP code must be exactly 5 digits.');
            return;
        }
        // Auto-format to show only digits
        field.value = digitsOnly;
    } else if (fieldName.includes('fico')) {
        const ficoValue = parseInt(digitsOnly);
        if (ficoValue < 300 || ficoValue > 850) {
            showErrorMessage(field, 'FICO score must be between 300 and 850.');
            return;
        }
        field.value = digitsOnly;
    } else if (fieldName.includes('term') || fieldName.includes('length') || fieldName.includes('number')) {
        const termValue = parseInt(digitsOnly);
        if (termValue < 0) {
            showErrorMessage(field, 'This value must be greater than 0.');
            return;
        }
        field.value = digitsOnly;
    } else if (fieldName.includes('rate')) {
        const rateValue = parseFloat(value);
        if (rateValue < 0 || rateValue > 100) {
            showErrorMessage(field, 'Rate must be between 0% and 100%.');
            return;
        }
    }
}

/**
 * Prevents non-numeric characters from being typed
 */
function preventNonNumeric(event) {
    const key = event.key;
    const field = event.target;
    const value = field.value;
    
    // Allow: backspace, delete, tab, escape, enter, and navigation keys
    if ([8, 9, 27, 13, 46, 37, 38, 39, 40].indexOf(event.keyCode) !== -1) {
        return;
    }
    
    // Allow decimal point (but only one)
    if (key === '.' && value.indexOf('.') === -1) {
        return;
    }
    
    // Allow minus sign (but only at the beginning)
    if (key === '-' && value.length === 0) {
        return;
    }
    
    // Allow only digits
    if (!/\d/.test(key)) {
        event.preventDefault();
        showTemporaryMessage(field, 'Only numbers, decimal points, and minus signs are allowed.');
    }
}

/**
 * Validates field-specific rules
 */
function validateFieldSpecificRules(field, value) {
    const fieldName = field.name.toLowerCase();
    const numValue = parseFloat(value);
    
    if (fieldName.includes('fico')) {
        if (numValue < 300 || numValue > 850) {
            showErrorMessage(field, 'FICO score must be between 300 and 850.');
        }
    } else if (fieldName.includes('rate')) {
        if (numValue < 0 || numValue > 100) {
            showErrorMessage(field, 'Rate must be between 0% and 100%.');
        }
    } else if (fieldName.includes('term') || fieldName.includes('length') || fieldName.includes('number')) {
        if (numValue < 0) {
            showErrorMessage(field, 'This value must be greater than 0.');
        }
    } else if (fieldName.includes('balance') || fieldName.includes('payment') || fieldName.includes('amount') || fieldName.includes('value') || fieldName.includes('tax') || fieldName.includes('debt')) {
        if (numValue < 0) {
            showErrorMessage(field, 'This value cannot be negative.');
        }
    }
}

/**
 * Shows error message below the field
 */
function showErrorMessage(field, message) {
    // Remove any existing error message
    removeErrorMessage(field);
    
    // Create error message element
    const errorDiv = document.createElement('div');
    errorDiv.className = 'numeric-error-message';
    errorDiv.style.cssText = `
        color: #dc3545;
        font-size: 0.875rem;
        margin-top: 0.25rem;
        display: block;
    `;
    errorDiv.textContent = message;
    
    // Add error styling to field
    field.style.borderColor = '#dc3545';
    field.style.boxShadow = '0 0 0 0.2rem rgba(220, 53, 69, 0.25)';
    
    // Insert error message to the end of the field's parent node
    field.parentNode.insertBefore(errorDiv, field.parentNode.lastChild);
}

/**
 * Shows temporary message (disappears after 3 seconds)
 */
function showTemporaryMessage(field, message) {
    // Remove any existing temporary message
    removeTemporaryMessage(field);
    
    // Create temporary message element
    const tempDiv = document.createElement('div');
    tempDiv.className = 'temporary-message';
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
 * Removes error message
 */
function removeErrorMessage(field) {
    const existingError = field.parentNode.querySelector('.numeric-error-message');
    if (existingError) {
        existingError.parentNode.removeChild(existingError);
    }
    
    // Remove error styling
    field.style.borderColor = '';
    field.style.boxShadow = '';
}

/**
 * Removes temporary message
 */
function removeTemporaryMessage(field) {
    const existingTemp = field.parentNode.querySelector('.temporary-message');
    if (existingTemp) {
        existingTemp.parentNode.removeChild(existingTemp);
    }
}

/**
 * Form submission validation
 */
document.addEventListener('submit', function(event) {
    const form = event.target;
    const numericFields = form.querySelectorAll('.numeric-input:not(.phone-input)');
    let hasErrors = false;
    
    numericFields.forEach(function(field) {
        if (field.value && field.value.trim() !== '') {
            // Trigger validation
            const inputEvent = new Event('input', { bubbles: true });
            field.dispatchEvent(inputEvent);
            
            // Check if there's an error message
            const errorMessage = field.parentNode.querySelector('.numeric-error-message');
            if (errorMessage) {
                hasErrors = true;
            }
        }
    });
    
    if (hasErrors) {
        event.preventDefault();
        alert('Please correct the errors in the form before submitting.');
    }
}); 