/**
 * Date Field Validation and Formatting
 * Automatically formats date fields to DD/MM/YYYY format with auto-insertion of slashes
 */

document.addEventListener('DOMContentLoaded', function() {
    // Get all birth date input fields (MM/YYYY format) - check these first to avoid conflicts
    const birthDateFields = document.querySelectorAll('input[name*="birth_date"], .birth-date-input');
    
    birthDateFields.forEach(function(field) {
        // Set placeholder to MM/YYYY format
        field.placeholder = 'MM/YYYY (e.g., 12/1990)';
        
        // Add event listeners for birth date formatting
        field.addEventListener('input', formatBirthDateInput);
        field.addEventListener('keydown', handleBirthDateKeydown);
        field.addEventListener('blur', validateBirthDateInput);
        field.addEventListener('focus', clearInvalidBirthDate);
        
        // Add visual indicator for birth date fields
        field.classList.add('birth-date-input-field');
    });
    
    // Get all date input fields (MM/DD/YYYY format) - exclude birth date fields
    const dateFields = document.querySelectorAll('input[placeholder*="MM/DD/YYYY"], .date-input:not([name*="birth_date"]):not(.birth-date-input)');
    
    dateFields.forEach(function(field) {
        // Skip if this field is already handled as a birth date field
        if (field.name && field.name.includes('birth_date')) {
            return;
        }
        
        // Set placeholder to MM/DD/YYYY format
        field.placeholder = 'MM/DD/YYYY';
        
        // Add event listeners for date formatting
        field.addEventListener('input', formatDateInput);
        field.addEventListener('keydown', handleDateKeydown);
        field.addEventListener('blur', validateDateInput);
        field.addEventListener('focus', clearInvalidDate);
        
        // Add visual indicator for date fields
        field.classList.add('date-input-field');
    });
});

/**
 * Formats date input as user types
 */
function formatDateInput(event) {
    const field = event.target;
    let value = field.value;
    
    // Remove any existing error message
    removeDateErrorMessage(field);
    
    // Remove all non-digit characters
    const digitsOnly = value.replace(/\D/g, '');
    
    // Limit to 8 digits (MMDDYYYY)
    if (digitsOnly.length > 8) {
        return;
    }
    
    // Format with slashes based on input length
    let formattedValue = '';
    
    // Add month digits (first 2 digits)
    if (digitsOnly.length >= 1) {
        formattedValue += digitsOnly[0];
    }
    if (digitsOnly.length >= 2) {
        formattedValue += digitsOnly[1];
        // Always add slash after month (2 digits)
        if (digitsOnly.length >= 2) {
            formattedValue += '/';
        }
    }
    
    // Add day digits (next 2 digits)
    if (digitsOnly.length >= 3) {
        formattedValue += digitsOnly[2];
    }
    if (digitsOnly.length >= 4) {
        formattedValue += digitsOnly[3];
        // Always add slash after day (4 digits total)
        if (digitsOnly.length >= 4) {
            formattedValue += '/';
        }
    }
    
    // Add year digits (last 4 digits)
    if (digitsOnly.length >= 5) {
        formattedValue += digitsOnly[4];
    }
    if (digitsOnly.length >= 6) {
        formattedValue += digitsOnly[5];
    }
    if (digitsOnly.length >= 7) {
        formattedValue += digitsOnly[6];
    }
    if (digitsOnly.length >= 8) {
        formattedValue += digitsOnly[7];
    }
    
    // Update field value
    field.value = formattedValue;
    
    // Move cursor to end
    field.setSelectionRange(formattedValue.length, formattedValue.length);
}

/**
 * Handles special key events for date fields
 */
function handleDateKeydown(event) {
    const field = event.target;
    const key = event.key;
    const value = field.value;
    const cursorPosition = field.selectionStart;
    
    // Allow: backspace, delete, tab, escape, enter, and navigation keys
    if ([8, 9, 27, 13, 46, 37, 38, 39, 40].indexOf(event.keyCode) !== -1) {
        return;
    }
    
    // Allow only digits
    if (!/\d/.test(key)) {
        event.preventDefault();
        showTemporaryDateMessage(field, 'Only numbers are allowed in date fields.');
        return;
    }
}

/**
 * Validates date input on blur
 */
function validateDateInput(event) {
    const field = event.target;
    const value = field.value;
    
    // Remove any existing error message
    removeDateErrorMessage(field);
    
    // Skip validation if field is empty
    if (!value || value.trim() === '') {
        return;
    }
    
    // Check if format is correct (MM/DD/YYYY)
    const dateRegex = /^(\d{1,2})\/(\d{1,2})\/(\d{4})$/;
    const match = value.match(dateRegex);
    
    if (!match) {
        showDateErrorMessage(field, 'Please enter date in MM/DD/YYYY format (e.g., 12/25/2024).');
        return;
    }
    
    const month = parseInt(match[1], 10);
    const day = parseInt(match[2], 10);
    const year = parseInt(match[3], 10);
    
    // Validate day
    if (day < 1 || day > 31) {
        showDateErrorMessage(field, 'Day must be between 1 and 31.');
        return;
    }
    
    // Validate month
    if (month < 1 || month > 12) {
        showDateErrorMessage(field, 'Month must be between 1 and 12.');
        return;
    }
    
    // Validate year (reasonable range)
    if (year < 1900 || year > 2100) {
        showDateErrorMessage(field, 'Year must be between 1900 and 2100.');
        return;
    }
    
    // Check if date is valid (accounting for leap years, etc.)
    const date = new Date(year, month - 1, day);
    if (date.getFullYear() !== year || date.getMonth() !== month - 1 || date.getDate() !== day) {
        showDateErrorMessage(field, 'Invalid date. Please check day, month, and year.');
        return;
    }
    
    // Date is valid - add success styling
    field.classList.add('valid-date');
    field.classList.remove('invalid-date');
}

/**
 * Clears invalid date styling on focus
 */
function clearInvalidDate(event) {
    const field = event.target;
    field.classList.remove('invalid-date');
    field.classList.remove('valid-date');
}

/**
 * Shows date error message
 */
function showDateErrorMessage(field, message) {
    // Remove any existing error message
    removeDateErrorMessage(field);
    
    // Create error message element
    const errorDiv = document.createElement('div');
    errorDiv.className = 'date-error-message';
    errorDiv.style.cssText = `
        color: #dc3545;
        font-size: 0.875rem;
        margin-top: 0.25rem;
        display: block;
        font-weight: 500;
    `;
    errorDiv.textContent = message;
    
    // Add error styling to field
    field.classList.add('invalid-date');
    field.classList.remove('valid-date');
    
    // Insert error message to the end of the field's parent node
    field.parentNode.appendChild(errorDiv);
}

/**
 * Shows temporary message for date fields
 */
function showTemporaryDateMessage(field, message) {
    // Remove any existing temporary message
    removeTemporaryDateMessage(field);
    
    // Create temporary message element
    const tempDiv = document.createElement('div');
    tempDiv.className = 'temporary-date-message';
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
        animation: fadeIn 0.3s ease-in;
    `;
    tempDiv.textContent = message;
    
    // Insert temporary message
    field.parentNode.appendChild(tempDiv);
    
    // Remove after 3 seconds
    setTimeout(() => {
        if (tempDiv.parentNode) {
            tempDiv.parentNode.removeChild(tempDiv);
        }
    }, 3000);
}

/**
 * Removes date error message
 */
function removeDateErrorMessage(field) {
    const existingError = field.parentNode.querySelector('.date-error-message');
    if (existingError) {
        existingError.parentNode.removeChild(existingError);
    }
}

/**
 * Removes temporary date message
 */
function removeTemporaryDateMessage(field) {
    const existingTemp = field.parentNode.querySelector('.temporary-date-message');
    if (existingTemp) {
        existingTemp.parentNode.removeChild(existingTemp);
    }
}

/**
 * Form submission validation for date fields
 */
document.addEventListener('submit', function(event) {
    const form = event.target;
    const dateFields = form.querySelectorAll('.date-input-field');
    const birthDateFields = form.querySelectorAll('.birth-date-input-field');
    let hasDateErrors = false;
    let hasBirthDateErrors = false;
    
    // Validate regular date fields
    dateFields.forEach(function(field) {
        if (field.value && field.value.trim() !== '') {
            // Trigger validation
            const blurEvent = new Event('blur', { bubbles: true });
            field.dispatchEvent(blurEvent);
            
            // Check if there's an error message
            const errorMessage = field.parentNode.querySelector('.date-error-message');
            if (errorMessage) {
                hasDateErrors = true;
            }
        }
    });
    
    // Validate birth date fields (optional - only validate if not empty)
    birthDateFields.forEach(function(field) {
        if (field.value && field.value.trim() !== '') {
            // Trigger validation
            const blurEvent = new Event('blur', { bubbles: true });
            field.dispatchEvent(blurEvent);
            
            // Check if there's an error message
            const errorMessage = field.parentNode.querySelector('.birth-date-error-message');
            if (errorMessage) {
                hasBirthDateErrors = true;
            }
        }
    });
    
    if (hasDateErrors || hasBirthDateErrors) {
        event.preventDefault();
        alert('Please correct the date format errors before submitting.');
    }
});

/**
 * Birth Date Validation Functions
 */

/**
 * Formats birth date input as user types
 */
function formatBirthDateInput(event) {
    const field = event.target;
    let value = field.value;
    
    // Remove any existing error message
    removeBirthDateErrorMessage(field);
    
    // Remove all non-digit characters
    const digitsOnly = value.replace(/\D/g, '');
    
    // Limit to 6 digits (MMYYYY)
    if (digitsOnly.length > 6) {
        return;
    }
    
    // Format with slash based on input length
    let formattedValue = '';
    
    // Add month digits (first 2 digits)
    if (digitsOnly.length >= 1) {
        formattedValue += digitsOnly[0];
    }
    if (digitsOnly.length >= 2) {
        formattedValue += digitsOnly[1];
        // Always add slash after month (2 digits)
        if (digitsOnly.length >= 2) {
            formattedValue += '/';
        }
    }
    
    // Add year digits (last 4 digits)
    if (digitsOnly.length >= 3) {
        formattedValue += digitsOnly[2];
    }
    if (digitsOnly.length >= 4) {
        formattedValue += digitsOnly[3];
    }
    if (digitsOnly.length >= 5) {
        formattedValue += digitsOnly[4];
    }
    if (digitsOnly.length >= 6) {
        formattedValue += digitsOnly[5];
    }
    
    // Update field value
    field.value = formattedValue;
    
    // Move cursor to end
    field.setSelectionRange(formattedValue.length, formattedValue.length);
}

/**
 * Handles special key events for birth date fields
 */
function handleBirthDateKeydown(event) {
    const field = event.target;
    const key = event.key;
    
    // Allow: backspace, delete, tab, escape, enter, and navigation keys
    if ([8, 9, 27, 13, 46, 37, 38, 39, 40].indexOf(event.keyCode) !== -1) {
        return;
    }
    
    // Allow only digits
    if (!/\d/.test(key)) {
        event.preventDefault();
        showTemporaryBirthDateMessage(field, 'Only numbers are allowed in birth date fields.');
        return;
    }
}

/**
 * Validates birth date input on blur
 */
function validateBirthDateInput(event) {
    const field = event.target;
    const value = field.value;
    
    // Remove any existing error message
    removeBirthDateErrorMessage(field);
    
    // Skip validation if field is empty - birth date is optional
    if (!value || value.trim() === '') {
        field.classList.remove('invalid-birth-date');
        field.classList.remove('valid-birth-date');
        return;
    }
    
    // Check if format is correct (MM/YYYY)
    const dateRegex = /^(\d{1,2})\/(\d{4})$/;
    const match = value.match(dateRegex);
    
    if (!match) {
        showBirthDateErrorMessage(field, 'Please enter birth date in MM/YYYY format (e.g., 12/1990).');
        return;
    }
    
    const month = parseInt(match[1], 10);
    const year = parseInt(match[2], 10);
    
    // Validate month
    if (month < 1 || month > 12) {
        showBirthDateErrorMessage(field, 'Month must be between 01 and 12.');
        return;
    }
    
    // Validate year (reasonable range)
    const currentYear = new Date().getFullYear();
    if (year < 1900 || year > currentYear) {
        showBirthDateErrorMessage(field, `Year must be between 1900 and ${currentYear}.`);
        return;
    }
    
    // Birth date is valid - add success styling
    field.classList.add('valid-birth-date');
    field.classList.remove('invalid-birth-date');
}

/**
 * Clears invalid birth date styling on focus
 */
function clearInvalidBirthDate(event) {
    const field = event.target;
    field.classList.remove('invalid-birth-date');
    field.classList.remove('valid-birth-date');
}

/**
 * Shows birth date error message
 */
function showBirthDateErrorMessage(field, message) {
    // Remove any existing error message
    removeBirthDateErrorMessage(field);
    
    // Create error message element
    const errorDiv = document.createElement('div');
    errorDiv.className = 'birth-date-error-message';
    errorDiv.style.cssText = `
        color: #dc3545;
        font-size: 0.875rem;
        margin-top: 0.25rem;
        display: block;
        font-weight: 500;
    `;
    errorDiv.textContent = message;
    
    // Add error styling to field
    field.classList.add('invalid-birth-date');
    field.classList.remove('valid-birth-date');
    
    // Insert error message
    field.parentNode.appendChild(errorDiv);
}

/**
 * Shows temporary message for birth date fields
 */
function showTemporaryBirthDateMessage(field, message) {
    // Remove any existing temporary message
    removeTemporaryBirthDateMessage(field);
    
    // Create temporary message element
    const tempDiv = document.createElement('div');
    tempDiv.className = 'temporary-birth-date-message';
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
        animation: fadeIn 0.3s ease-in;
    `;
    tempDiv.textContent = message;
    
    // Insert temporary message
    field.parentNode.appendChild(tempDiv);
    
    // Remove after 3 seconds
    setTimeout(() => {
        if (tempDiv.parentNode) {
            tempDiv.parentNode.removeChild(tempDiv);
        }
    }, 3000);
}

/**
 * Removes birth date error message
 */
function removeBirthDateErrorMessage(field) {
    const existingError = field.parentNode.querySelector('.birth-date-error-message');
    if (existingError) {
        existingError.parentNode.removeChild(existingError);
    }
}

/**
 * Removes temporary birth date message
 */
function removeTemporaryBirthDateMessage(field) {
    const existingTemp = field.parentNode.querySelector('.temporary-birth-date-message');
    if (existingTemp) {
        existingTemp.parentNode.removeChild(existingTemp);
    }
} 