"""
Generate Registry of Open Data on AWS metadata for the PhysioNet open datasets.

Lists the datasets in the physionet-open S3 bucket, looks up their latest
published version with a single PhysioNet API call, and writes one YAML file
per dataset to the datasets folder. Datasets that can't be described are
skipped rather than stopping the run, and a Markdown report lists them along
with any names that were shortened to fit the registry.
"""
import html
import os
import re

import boto3
import requests
import yaml
from botocore import UNSIGNED
from botocore.config import Config
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

BUCKET = 'physionet-open'
API_URL = 'https://physionet.org/api/v1/projects/published/'
USER_AGENT = 'aws-physionet-open-data metadata generator (https://github.com/MIT-LCP/aws-physionet-open-data)'
REQUEST_TIMEOUT = 60

YAML_DIR = 'datasets'
REPORT_PATH = 'metadata-report.md'

# Limits on Name in the registry schema
MIN_NAME_LENGTH = 5
MAX_NAME_LENGTH = 130

# The standard PhysioNet citation shown on every project page
PHYSIONET_CITATION = (
    'Pollard, T., Moody, B. E., Lehman, L., Gow, B., Fernandes, C., Xie, C., Johnson, A., Mark, R. G., & '
    'Heldt, T. (2026). PhysioNet as a global platform for biomedical research. Nature Health. '
    'https://doi.org/10.1038/s44360-026-00096-z. Available from: https://pmc.ncbi.nlm.nih.gov/articles/PMC13641116/'
)

# Reviewed titles that fit the registry Name limit. These names are already
# published in the registry, so they are kept as they are.
NAME_OVERRIDES = {
    'eeg-eye-gaze-for-fls-tasks': (
        'Integration of EEG and Eye-Gaze Datasets for Performance Evaluation in Fundamentals of '
        'Laparoscopic Surgery (FLS) Tasks'
    ),
    'heartcycle': (
        'HeartCycle: A comprehensive dataset of synchronized impedance cardiography and '
        'echocardiography for hemodynamic predictions'
    ),
    'icehg-ds': (
        'Induced Cesarean EHG DataSet (ICEHG DS): Electrohysterogram records of pregnancies '
        'ending in induced and cesarean delivery'
    ),
    'in-gauge-and-en-gage': (
        "In-Gauge and En-Gage: Occupants' Behaviour, Engagement, Emotion, and Comfort Indoors "
        'with Heterogeneous Sensors and Wearables'
    ),
    'senssmarttech': (
        'SensSmartTech database of cardiovascular signals synchronously recorded by ECG, PCG, PPG '
        'and accelerometer'
    ),
    'vitaldb-arrhythmia': (
        'VitalDB Arrhythmia Database: Anesthesiologist-Validated Intraoperative Arrhythmia '
        'Dataset with Beat and Rhythm Labels'
    ),
}


def get_bucket_slugs(bucket_name):
    """List the top-level prefixes (one per dataset) of the bucket, without credentials."""
    s3 = boto3.client('s3', config=Config(signature_version=UNSIGNED))
    paginator = s3.get_paginator('list_objects_v2')
    slugs = []
    for page in paginator.paginate(Bucket=bucket_name, Delimiter='/'):
        slugs.extend(prefix['Prefix'].strip('/') for prefix in page.get('CommonPrefixes', []))
    return slugs


def get_latest_projects():
    """Return the latest published version of every PhysioNet project, by slug."""
    session = requests.Session()
    retries = Retry(total=5, backoff_factor=2, status_forcelist=(429, 500, 502, 503, 504))
    session.mount('https://', HTTPAdapter(max_retries=retries))
    response = session.get(API_URL, headers={'User-Agent': USER_AGENT}, timeout=REQUEST_TIMEOUT)
    response.raise_for_status()
    return {project['slug']: project for project in response.json() if project.get('is_latest_version')}


def clean_html(text):
    text = re.sub(r'<[^>]+>', '', text or '')
    text = html.unescape(text)
    text = text.replace('\xa0', ' ').replace(' ', ' ')
    return re.sub(r'\s+', ' ', text).strip()


def shorten_name(name):
    """Shorten a name to the registry limit by cutting at the last word boundary and appending '…'."""
    if len(name) <= MAX_NAME_LENGTH:
        return name
    cut = name[:MAX_NAME_LENGTH - 1]
    if name[len(cut)] != ' ' and ' ' in cut:
        cut = cut[:cut.rfind(' ')]
    return cut.rstrip(' ,;:-–') + '…'


def build_citation(project):
    """
    Return the citation text shown on the project page (dataset citation,
    original publication and the standard PhysioNet citation), or None if
    the API doesn't provide a dataset citation or publication.
    """
    citation = clean_html(project.get('citation'))
    publication = project.get('publication') or {}
    publication_text = clean_html(' '.join(filter(None, (publication.get('citation'), publication.get('url')))))
    if not citation and not publication_text:
        return None
    parts = []
    if citation:
        parts.append(f'When using this resource, please cite: {citation}')
    if publication_text:
        lead = 'Additionally' if citation else 'When using this resource'
        parts.append(f'{lead}, please cite the original publication: {publication_text}')
    parts.append(f'Please include the standard citation for PhysioNet: {PHYSIONET_CITATION}')
    return ' '.join(parts)


def build_metadata(slug, project):
    """
    Return (metadata, original title if the name was shortened, else None).
    Raise ValueError if the dataset can't be described.
    """
    license_name = (project.get('license') or {}).get('name')
    if not license_name:
        raise ValueError('no license in the API response')
    title = clean_html(project.get('title'))
    name = NAME_OVERRIDES.get(slug) or shorten_name(title)
    if not MIN_NAME_LENGTH <= len(name) <= MAX_NAME_LENGTH:
        raise ValueError(f'name has {len(name)} characters; expected {MIN_NAME_LENGTH}-{MAX_NAME_LENGTH}')
    doi = project.get('version_doi')
    link = f'https://doi.org/{doi}' if doi else f'https://physionet.org/content/{slug}/'
    metadata = {
        'Name': name,
        'Description': clean_html(project.get('abstract')),
        'Documentation': link,
        'Contact': 'https://physionet.org/about/#contact_us',
        'ManagedBy': '[PhysioNet](https://physionet.org/)',
        'UpdateFrequency': 'Not updated',
        'Tags': ['aws-pds', 'life sciences', 'health', 'medicine'],
        'License': license_name,
        'Resources': [
            {
                'Description': link,
                'ARN': f'arn:aws:s3:::{BUCKET}/{slug}/',
                'Region': 'us-east-1',
                'Type': 'S3 Bucket'
            }
        ],
        'ADXCategories': ['Healthcare & Life Sciences Data']
    }
    citation = build_citation(project)
    if citation:
        metadata['Citation'] = citation
    shortened_from = title if slug not in NAME_OVERRIDES and name != title else None
    return metadata, shortened_from


def write_report(written, shortened, skipped):
    """Write a Markdown summary of the run, used as the body of the generated pull request."""
    lines = [f'Generated metadata for {written} datasets in the `{BUCKET}` bucket, validated with the AWS Open Data '
             'Registry schema and `_scripts/test.sh`.']
    if shortened:
        lines += ['', f'### Names shortened to {MAX_NAME_LENGTH} characters ({len(shortened)})', '',
                  'Please review these names:', '', '| Dataset | Original title | Registry name |', '|---|---|---|']
        lines += [f'| `{slug}` | {title} | {name} |' for slug, title, name in shortened]
    if skipped:
        lines += ['', f'### Datasets skipped ({len(skipped)})', '', '| Dataset | Reason |', '|---|---|']
        lines += [f'| `{slug}` | {reason} |' for slug, reason in skipped]
    with open(REPORT_PATH, 'w', encoding='utf-8') as report:
        report.write('\n'.join(lines) + '\n')


def main():
    os.makedirs(YAML_DIR, exist_ok=True)
    projects = get_latest_projects()
    written, shortened, skipped = 0, [], []
    for slug in get_bucket_slugs(BUCKET):
        project = projects.get(slug)
        if project is None:
            skipped.append((slug, 'no published project with this slug'))
            continue
        try:
            metadata, shortened_from = build_metadata(slug, project)
        except ValueError as error:
            skipped.append((slug, str(error)))
            continue
        if shortened_from:
            shortened.append((slug, shortened_from, metadata['Name']))
        with open(os.path.join(YAML_DIR, f'{slug}.yaml'), 'w', encoding='utf-8') as yaml_file:
            yaml.dump(metadata, yaml_file, default_flow_style=False, sort_keys=False, allow_unicode=True)
        written += 1

    for slug, title, name in shortened:
        print(f'Shortened name for {slug}: {title!r} -> {name!r}')
    for slug, reason in skipped:
        print(f'WARNING: skipped {slug}: {reason}')
    write_report(written, shortened, skipped)
    print(f'Wrote {written} YAML files to {YAML_DIR}/ ({len(shortened)} names shortened, {len(skipped)} skipped).')


if __name__ == '__main__':
    main()
