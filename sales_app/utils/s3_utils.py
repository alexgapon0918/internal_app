"""
S3 utility functions for bulk PDF generation.
Handles uploading PDFs directly to S3 and generating download links.
"""

import boto3
import logging
from datetime import datetime, timedelta
from django.conf import settings
from django.core.files.base import ContentFile
from botocore.exceptions import ClientError, NoCredentialsError

from sales_app.utils.zip_code import format_zip_code

logger = logging.getLogger(__name__)


class S3Manager:
    """Manages S3 operations for bulk PDF generation."""
    
    def __init__(self):
        self.s3_client = None
        self.bucket_name = settings.AWS_STORAGE_BUCKET_NAME
        self._initialize_client()
    
    def _initialize_client(self):
        """Initialize S3 client with credentials."""
        try:
            self.s3_client = boto3.client(
                's3',
                aws_access_key_id=settings.AWS_ACCESS_KEY_ID,
                aws_secret_access_key=settings.AWS_SECRET_ACCESS_KEY,
                region_name=settings.AWS_S3_REGION_NAME
            )
            logger.info("S3 client initialized successfully")
        except NoCredentialsError:
            logger.error("AWS credentials not found")
            raise
        except Exception as e:
            logger.error(f"Failed to initialize S3 client: {str(e)}")
            raise
    
    def upload_pdf_to_s3(self, pdf_bytes, s3_key, content_type='application/pdf'):
        """
        Upload PDF bytes directly to S3.
        
        Args:
            pdf_bytes (bytes): PDF content as bytes
            s3_key (str): S3 object key (path)
            content_type (str): MIME type of the file
            
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            if not self.s3_client:
                logger.error("S3 client not initialized")
                return False
                
            if not self.bucket_name:
                logger.error("S3 bucket name not configured")
                return False
                
            logger.info(f"Uploading PDF to S3: bucket={self.bucket_name}, key={s3_key}, size={len(pdf_bytes)} bytes")
            
            self.s3_client.put_object(
                Bucket=self.bucket_name,
                Key=s3_key,
                Body=pdf_bytes,
                ContentType=content_type,
                ACL='private'
            )
            logger.info(f"Successfully uploaded PDF to S3: {s3_key}")
            return True
        except ClientError as e:
            logger.error(f"Failed to upload PDF to S3: {str(e)}")
            return False
        except Exception as e:
            logger.error(f"Unexpected error uploading to S3: {str(e)}")
            return False
    
    def generate_presigned_url(self, s3_key, expiration=3600):
        """
        Generate a presigned URL for downloading a file from S3.
        
        Args:
            s3_key (str): S3 object key
            expiration (int): URL expiration time in seconds (default: 1 hour)
            
        Returns:
            str: Presigned URL or None if failed
        """
        try:
            url = self.s3_client.generate_presigned_url(
                'get_object',
                Params={'Bucket': self.bucket_name, 'Key': s3_key},
                ExpiresIn=expiration
            )
            logger.info(f"Generated presigned URL for: {s3_key}")
            return url
        except ClientError as e:
            logger.error(f"Failed to generate presigned URL: {str(e)}")
            return None
        except Exception as e:
            logger.error(f"Unexpected error generating presigned URL: {str(e)}")
            return None
    
    def upload_csv_to_s3(self, csv_content, s3_key):
        """
        Upload CSV content to S3.
        
        Args:
            csv_content (str): CSV content as string
            s3_key (str): S3 object key
            
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            self.s3_client.put_object(
                Bucket=self.bucket_name,
                Key=s3_key,
                Body=csv_content.encode('utf-8'),
                ContentType='text/csv',
                ACL='private'
            )
            logger.info(f"Successfully uploaded CSV to S3: {s3_key}")
            return True
        except ClientError as e:
            logger.error(f"Failed to upload CSV to S3: {str(e)}")
            return False
        except Exception as e:
            logger.error(f"Unexpected error uploading CSV to S3: {str(e)}")
            return False
    
    def list_objects_in_folder(self, folder_prefix):
        """
        List all objects in a specific S3 folder.
        
        Args:
            folder_prefix (str): S3 folder prefix
            
        Returns:
            list: List of object keys in the folder
        """
        try:
            response = self.s3_client.list_objects_v2(
                Bucket=self.bucket_name,
                Prefix=folder_prefix
            )
            objects = []
            if 'Contents' in response:
                for obj in response['Contents']:
                    objects.append({
                        'key': obj['Key'],
                        'size': obj['Size'],
                        'last_modified': obj['LastModified']
                    })
            return objects
        except ClientError as e:
            logger.error(f"Failed to list objects in folder: {str(e)}")
            return []
        except Exception as e:
            logger.error(f"Unexpected error listing objects: {str(e)}")
            return []
    
    def delete_object(self, s3_key):
        """
        Delete an object from S3.
        
        Args:
            s3_key (str): S3 object key
            
        Returns:
            bool: True if successful, False otherwise
        """
        try:
            self.s3_client.delete_object(
                Bucket=self.bucket_name,
                Key=s3_key
            )
            logger.info(f"Successfully deleted object from S3: {s3_key}")
            return True
        except ClientError as e:
            logger.error(f"Failed to delete object from S3: {str(e)}")
            return False
        except Exception as e:
            logger.error(f"Unexpected error deleting object: {str(e)}")
            return False


def generate_s3_key(user_id, pdf_type, batch_id, filename):
    """
    Generate a consistent S3 key for a PDF file.
    
    Args:
        user_id (int): User ID
        pdf_type (str): Type of PDF (book, rebuttals, one-pagers, etc.)
        batch_id (str): Batch identifier (format: bulk_{type}_{MMDDYYYY}_{count}ids)
        filename (str): Original filename
        
    Returns:
        str: S3 key path
    """
    return f"{batch_id}/{filename}"


def generate_batch_folder_key(batch_id):
    """
    Generate S3 folder key for a batch.
    
    Args:
        batch_id (str): Batch identifier (format: bulk_{type}_{MMDDYYYY}_{count}ids)
        
    Returns:
        str: S3 folder key
    """
    return f"{batch_id}/"


def generate_batch_id(pdf_type, user_count):
    """
    Generate batch ID in the required format: bulk_{type}_{MMDDYYYY}_{count}ids
    
    Args:
        pdf_type (str): Type of PDF (book, rebuttals, one-pagers, etc.)
        user_count (int): Number of user IDs in the batch
        
    Returns:
        str: Batch ID in format bulk_{type}_{MMDDYYYY}_{count}ids
    """
    from datetime import datetime
    
    # Map PDF types to folder names
    type_mapping = {
        'book': 'book',
        'rebuttals': 'rebuttals', 
        'one-pager': 'one-pagers',
        'book+rebuttals': 'book_rebuttals'
    }
    
    folder_type = type_mapping.get(pdf_type, pdf_type)
    
    # Get current date in MMDDYYYY format
    now = datetime.now()
    date_str = now.strftime("%m%d%Y")
    
    return f"bulk_{folder_type}_{date_str}_{user_count}ids"


def create_batch_summary_csv(successful_generations, failed_generations, batch_id, user_data=None):
    """
    Create a CSV summary of the batch generation results with client names and addresses.
    
    Args:
        successful_generations (list): List of successful generation records
        failed_generations (list): List of failed generation records
        batch_id (str): Batch identifier
        user_data (dict): Optional dict mapping user_id to user data
        
    Returns:
        str: CSV content as string
    """
    import csv
    import io
    from datetime import datetime
    
    output = io.StringIO()
    writer = csv.writer(output)
    
    # Write header with client information
    writer.writerow(['User ID', 'First Name', 'Last Name', 'Full Address', 'City', 'State', 'Zip Code', 'Status', 'PDF Type', 'Filename', 'Error Message', 'Generated At'])
    
    # Write successful generations
    for record in successful_generations:
        user_id = record['user_id']
        user_info = user_data.get(user_id, {}) if user_data else {}
        
        # Build full address - ensure all values are strings
        address_parts = []
        if user_info.get('address'):
            address_parts.append(str(user_info['address']))
        if user_info.get('city'):
            address_parts.append(str(user_info['city']))
        if user_info.get('state'):
            address_parts.append(str(user_info['state']))
        if user_info.get('zip_code'):
            address_parts.append(format_zip_code(user_info['zip_code']))
        full_address = ', '.join(address_parts) if address_parts else ''
        
        # Handle multiple files for the same user (book+rebuttals case)
        if 'all_files' in record and len(record['all_files']) > 1:
            # Multiple files - show all filenames
            filenames = ', '.join([file_info['filename'] for file_info in record['all_files']])
        else:
            # Single file
            filenames = str(record['filename'])
        
        writer.writerow([
            str(user_id),
            str(user_info.get('first_name', '')),
            str(user_info.get('last_name', '')),
            full_address,
            str(user_info.get('city', '')),
            str(user_info.get('state', '')),
            format_zip_code(user_info.get('zip_code', '')),
            'SUCCESS',
            str(record['pdf_type']),
            filenames,
            '',
            str(record['generated_at'])
        ])
    
    # Write failed generations
    for user_id, error_msg in failed_generations:
        user_info = user_data.get(user_id, {}) if user_data else {}
        
        # Build full address - ensure all values are strings
        address_parts = []
        if user_info.get('address'):
            address_parts.append(str(user_info['address']))
        if user_info.get('city'):
            address_parts.append(str(user_info['city']))
        if user_info.get('state'):
            address_parts.append(str(user_info['state']))
        if user_info.get('zip_code'):
            address_parts.append(format_zip_code(user_info['zip_code']))
        full_address = ', '.join(address_parts) if address_parts else ''
        
        writer.writerow([
            str(user_id),
            str(user_info.get('first_name', '')),
            str(user_info.get('last_name', '')),
            full_address,
            str(user_info.get('city', '')),
            str(user_info.get('state', '')),
            format_zip_code(user_info.get('zip_code', '')),
            'FAILED',
            '',
            '',
            str(error_msg),
            datetime.now().isoformat()
        ])
    
    return output.getvalue()


# Global S3 manager instance
s3_manager = S3Manager()
