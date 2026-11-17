"""
Django management command to fix PDF page boxes in batch.

Usage:
    python manage.py fix_pdf_boxes /path/to/input/directory /path/to/output/directory
    python manage.py fix_pdf_boxes /path/to/input/file.pdf /path/to/output/file.pdf
"""

import os
import sys
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from sales_app.utils.pdf_box_fixer import fix_pdf_file


class Command(BaseCommand):
    help = 'Fix PDF page boxes (TrimBox, BleedBox, MediaBox) for PDF files with crop marks'

    def add_arguments(self, parser):
        parser.add_argument(
            'input_path',
            type=str,
            help='Input PDF file or directory containing PDF files'
        )
        parser.add_argument(
            'output_path',
            type=str,
            help='Output PDF file or directory for fixed PDF files'
        )
        parser.add_argument(
            '--recursive',
            action='store_true',
            help='Process PDFs recursively in subdirectories'
        )
        parser.add_argument(
            '--overwrite',
            action='store_true',
            help='Overwrite existing output files'
        )

    def handle(self, *args, **options):
        input_path = Path(options['input_path'])
        output_path = Path(options['output_path'])
        recursive = options['recursive']
        overwrite = options['overwrite']

        if not input_path.exists():
            raise CommandError(f'Input path does not exist: {input_path}')

        # Process single file
        if input_path.is_file():
            if not input_path.suffix.lower() == '.pdf':
                raise CommandError(f'Input file is not a PDF: {input_path}')
            
            if output_path.exists() and not overwrite:
                raise CommandError(
                    f'Output file already exists: {output_path}. Use --overwrite to replace it.'
                )
            
            # Create output directory if needed
            output_path.parent.mkdir(parents=True, exist_ok=True)
            
            self.stdout.write(f'Processing: {input_path} -> {output_path}')
            if fix_pdf_file(str(input_path), str(output_path)):
                self.stdout.write(
                    self.style.SUCCESS(f'Successfully fixed: {output_path}')
                )
            else:
                raise CommandError(f'Failed to fix PDF: {input_path}')
            return

        # Process directory
        if not input_path.is_dir():
            raise CommandError(f'Input path is neither a file nor a directory: {input_path}')

        # Create output directory if it doesn't exist
        output_path.mkdir(parents=True, exist_ok=True)

        # Find all PDF files
        if recursive:
            pdf_files = list(input_path.rglob('*.pdf'))
        else:
            pdf_files = list(input_path.glob('*.pdf'))

        if not pdf_files:
            self.stdout.write(self.style.WARNING('No PDF files found'))
            return

        self.stdout.write(f'Found {len(pdf_files)} PDF file(s) to process')

        # Process each PDF
        success_count = 0
        error_count = 0

        for pdf_file in pdf_files:
            # Calculate relative path to preserve directory structure
            try:
                relative_path = pdf_file.relative_to(input_path)
                output_file = output_path / relative_path
            except ValueError:
                # If files are on different drives (Windows), use filename only
                output_file = output_path / pdf_file.name

            # Create output subdirectories if needed
            output_file.parent.mkdir(parents=True, exist_ok=True)

            # Skip if file exists and overwrite is False
            if output_file.exists() and not overwrite:
                self.stdout.write(
                    self.style.WARNING(f'Skipping (exists): {pdf_file} -> {output_file}')
                )
                continue

            self.stdout.write(f'Processing: {pdf_file} -> {output_file}')
            
            if fix_pdf_file(str(pdf_file), str(output_file)):
                success_count += 1
                self.stdout.write(
                    self.style.SUCCESS(f'  ✓ Fixed: {output_file}')
                )
            else:
                error_count += 1
                self.stdout.write(
                    self.style.ERROR(f'  ✗ Failed: {pdf_file}')
                )

        # Summary
        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS(f'Successfully processed: {success_count}'))
        if error_count > 0:
            self.stdout.write(self.style.ERROR(f'Failed: {error_count}'))

