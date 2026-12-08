"""Connect personal OneDrive and upload reviewed application documents."""
import argparse
from pathlib import Path
import requests
from job_tools import onedrive

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('connect', help='Sign in and verify the existing resumes_2026 folder; uploads nothing.')
    save = commands.add_parser('upload', help='Upload a reviewed resume and matching cover letter.')
    save.add_argument('--company', required=True)
    save.add_argument('--position', required=True)
    save.add_argument('--resume', type=Path, required=True)
    save.add_argument('--cover-letter', type=Path, required=True)
    save.add_argument('--reviewed', action='store_true', help='Confirm both documents have been reviewed.')
    args = parser.parse_args(argv)
    try:
        if args.command == 'upload':
            if not args.reviewed:
                raise ValueError('Review both documents and pass --reviewed before uploading.')
            onedrive.folder_name(args.company, args.position)
            for source in (args.resume, args.cover_letter):
                if not source.is_file() or source.suffix.lower() not in {'.docx', '.pdf'}:
                    raise ValueError(f'Expected an existing DOCX or PDF: {source}')
                if not 0 < source.stat().st_size <= 250 * 1024 * 1024:
                    raise ValueError('Documents must be nonempty and at most 250 MB.')
        with requests.Session() as session:
            session.headers['Authorization'] = 'Bearer ' + onedrive.access_token()
            parent = onedrive.parent_folder(session)
            if args.command == 'connect':
                print('Connected. Destination:', parent['webUrl'])
            else:
                onedrive.upload(session, parent, args.company, args.position, args.resume, args.cover_letter)
    except (ValueError, requests.RequestException, OSError) as error:
        if isinstance(error, requests.RequestException):
            parser.exit(1, 'OneDrive network request failed. Retry when the connection is available.\n')
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
