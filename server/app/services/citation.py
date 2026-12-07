"""
How data taken here are cited.

One sentence in the form DataCite recommends — creators, year, title, what it
is, who holds it, and the identifier:

    Maria Rossi; Luca Bianchi (2026). Alpha capture on 14N [Data set]. Zenodo.
    https://doi.org/10.5281/zenodo.1234567

The names are written as the experiment description gives them.

It is written wherever someone may want to copy it: the run page, the README
of an exported dataset, a run's metadata.json and its RO-Crate. Before the
data have a DOI the same sentence ends with their permanent identifier
(urn:uuid:…), which names them without saying where to find them.

Nothing here needs the application or the network.
"""

from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional


def doi_address(doi: Optional[str]) -> Optional[str]:
    return f'https://doi.org/{doi}' if doi else None


def names(creators: Iterable[Any]) -> str:
    """The creators as one text; '' when nobody is named."""
    found: List[str] = []
    for creator in creators or []:
        name = creator.get('name') if isinstance(creator, dict) else creator
        if isinstance(name, str) and name.strip():
            found.append(name.strip())
    return '; '.join(found)


def year_of(value: Any) -> Optional[str]:
    """The year of a date given as text (ISO 8601) or as a datetime."""
    if isinstance(value, datetime):
        return str(value.year)
    if isinstance(value, str) and len(value) >= 4 and value[:4].isdigit():
        return value[:4]
    return None


def text(title: Optional[str], creators: Iterable[Any] = (), year: Optional[str] = None,
         publisher: Optional[str] = None, doi: Optional[str] = None,
         identifier: Optional[str] = None, version: Optional[str] = None) -> str:
    """
    The sentence. Every part is optional but the title; a part that is not
    known is left out rather than written as "unknown".
    """
    who = names(creators)
    parts = []
    what = (title or 'Untitled data').strip().rstrip('.')
    if who:
        parts.append(f'{who} ({year}).' if year else f'{who}.')
        parts.append(f'{what} [Data set].')
    else:
        # No authors: the title leads (APA), not an empty "(2026).".
        parts.append(f'{what} ({year}) [Data set].' if year else f'{what} [Data set].')
    if version:
        parts.append(f'Version {version}.')
    if publisher:
        parts.append(f"{publisher.strip().rstrip('.')}.")
    where = doi_address(doi) or identifier
    if where:
        parts.append(where)
    return ' '.join(parts)


def for_experiment(experiment: Dict[str, Any], year: Optional[str] = None) -> str:
    """Citing the experiment as a whole, from its description (experiment_info.summary)."""
    return text(experiment.get('Title'), experiment.get('Creators') or [], year,
                publisher=experiment.get('Facility'), doi=experiment.get('DOI'),
                identifier=experiment.get('Identifier'))


def for_run(snapshot: Dict[str, Any], deposit: Optional[Dict[str, Any]] = None) -> str:
    """
    Citing one run, from its metadata.json content.

    With a DOI the run is cited as the dataset that DOI names: `deposit` is
    what was sent to the repository (title, creators, publication date,
    publisher), where this installation made the deposit. Without it — a DOI
    entered by hand — the experiment's description stands in.
    """
    experiment = snapshot.get('Experiment') or {}
    doi = snapshot.get('DOI')
    year = year_of(snapshot.get('Stop Time')) or year_of(snapshot.get('Start Time'))
    if doi:
        if deposit:
            return text(deposit.get('title') or experiment.get('Title'),
                        deposit.get('creators') or experiment.get('Creators') or [],
                        year_of(deposit.get('publication_date')) or year,
                        publisher=deposit.get('publisher'), doi=doi, version=deposit.get('version'))
        return text(experiment.get('Title'), experiment.get('Creators') or [], year, doi=doi)
    title = f"Run {snapshot.get('Run Number')}"
    if experiment.get('Title'):
        title += f" of {experiment['Title']}"
    return text(title, experiment.get('Creators') or [], year, publisher=experiment.get('Facility'),
                identifier=snapshot.get('Identifier'))
