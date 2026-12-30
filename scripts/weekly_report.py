"""Reports what the community changed in the spreadsheet of truth, and what the site is
still missing, as Markdown.

    python scripts/weekly_report.py OLD_DIR [NEW_DIR] > report.md

OLD_DIR and NEW_DIR are two copies of data/source/ (the daily backup's CSVs); NEW_DIR
defaults to data/source. Run weekly by .github/workflows/weekly-report.yml, which takes
OLD_DIR from git history and files the report as a GitHub issue.

Only gig tabs ("22-San Francisco") are compared, and only Show ID, Artist, Title and
Identification Status: link, pitch and BPM edits change daily and aren't reported.
Exits 0 either way; the first line of output is "CHANGES: n" for the workflow to read.
"""
import csv, difflib, io, json, re, sys, urllib.request
from collections import Counter
from pathlib import Path

GIG_TAB = re.compile(r'^(\d+)-')
norm = lambda s: re.sub(r'\s+', ' ', s or '').strip()
is_unknown = lambda s: norm(s).lower() in ('', 'unknown')


def tab_names(folder):
    """{file name: tab title} from _tabs.csv, gig tabs only."""
    index = folder / '_tabs.csv'
    if not index.exists():
        return {}
    rows = list(csv.reader(index.open(encoding='utf-8')))[1:]
    return {r[1]: r[0] for r in rows if len(r) > 1 and GIG_TAB.match(r[0])}


def tracks(path):
    """[(show, unique id, artist, title, status)] for a gig tab's real track rows."""
    rows = list(csv.reader(path.open(encoding='utf-8')))
    key = lambda h: re.sub(r'\(.*?\)|#', '', h).strip().lower()
    for i, r in enumerate(rows[:5]):
        head = [key(c) for c in r]
        if 'artist' in head and 'title' in head:
            break
    else:
        return []
    col = lambda name: head.index(name) if name in head else None
    cols = [col('show id'), col('unique id'), col('artist'), col('title'), col('identification status')]
    out = []
    for r in rows[i + 1:]:
        t = tuple(norm(r[c]) if c is not None and c < len(r) else '' for c in cols)
        if t[4] == 'Administrative' or not (t[2] or t[3]):
            continue
        if not t[3] and not t[4]:
            continue  # the tab's own totals ("162", "0.97"), not a track
        out.append(t)
    return out


def song(t):
    return f'{t[2] or "Unknown"} – {t[3] or "Unknown"}'


def where(t, tab):
    return t[0] or tab


def compare(old, new, tab):
    """Lines for one tab, grouped: identified, corrected, added, removed, other."""
    removed = list((Counter(old) - Counter(new)).elements())
    added = list((Counter(new) - Counter(old)).elements())
    groups = {'Identified': [], 'Corrected': [], 'Added': [], 'Removed': [], 'Other changes': []}
    used = set()
    for o in removed:
        best, score = None, 0
        for j, n in enumerate(added):
            if j in used:
                continue
            if o[1] and o[1] == n[1]:
                s = 2  # same Unique ID: the same row, edited
            else:
                s = difflib.SequenceMatcher(None, f'{o[2]}|{o[3]}'.lower(), f'{n[2]}|{n[3]}'.lower()).ratio()
                if o[0] and n[0] and o[0] != n[0] and s <= 0.95:
                    s = 0
            if s > score:
                best, score = j, s
        if best is None or score < 0.6:
            groups['Removed'].append(o)
            continue
        used.add(best)
        n = added[best]
        was_unknown = is_unknown(o[2]) and is_unknown(o[3])
        if was_unknown and not (is_unknown(n[2]) and is_unknown(n[3])):
            groups['Identified'].append(f'[{where(n, tab)}] {song(n)}')
        elif (o[2], o[3]) != (n[2], n[3]):
            groups['Corrected'].append(f'[{where(n, tab)}] {song(o)} → **{song(n)}**')
        else:
            bits = []
            if o[4] != n[4]:
                bits.append(f'status {o[4] or "blank"} → {n[4] or "blank"}')
            if o[0] != n[0]:
                bits.append(f'show {o[0] or "blank"} → {n[0] or "blank"}')
            if o[1] != n[1]:
                bits.append(f'Unique ID {o[1] or "blank"} → {n[1] or "blank"}')
            groups['Other changes'].append(f'[{where(n, tab)}] {song(n)}: {", ".join(bits)}')
    has_ids = any(t[1] for t in new)
    groups['Added'] = [f'[{where(n, tab)}] {song(n)}' + (' (no Unique ID)' if has_ids and not n[1] else '')
                       for j, n in enumerate(added) if j not in used]
    # Unknown placeholders that vanished are almost always the rows listed under Added.
    gone = groups['Removed']
    blanks = sum(1 for o in gone if is_unknown(o[2]) and is_unknown(o[3]))
    groups['Removed'] = [f'[{where(o, tab)}] {song(o)}' for o in gone
                         if not (is_unknown(o[2]) and is_unknown(o[3]))]
    if blanks:
        groups['Removed'].append(f'{blanks} "Unknown – Unknown" placeholder{"s" if blanks > 1 else ""}')
    return groups


def site_gaps(new_dir, names):
    """What the site can't show yet: identified rows with no Unique ID whose song isn't
    already on that gig's page under another row, and setlist songs with no Master Songs row (read from the links sheet's published Tracks tab)."""
    no_id = Counter()  # by show: whole days can be unordered, so songs aren't listed
    for file, tab in names.items():
        rows = tracks(new_dir / file)
        if not any(t[1] for t in rows):
            continue  # older tabs have no Unique IDs at all; the site numbers those itself
        placed = {(t[2].lower(), t[3].lower()) for t in rows if t[1]}
        for t in rows:
            if (not t[1] and not (is_unknown(t[2]) and is_unknown(t[3]))
                    and (t[2].lower(), t[3].lower()) not in placed):
                no_id[where(t, tab)] += 1
    no_master, error = [], ''
    try:
        cfg = json.loads(Path('config.json').read_text())
        url = (f"https://docs.google.com/spreadsheets/d/e/{cfg['pubId']}/pub"
               f"?gid={cfg['tracksGid']}&single=true&output=csv")
        text = urllib.request.urlopen(url, timeout=120).read().decode('utf-8')
        seen = {}
        for r in csv.DictReader(io.StringIO(text)):
            tab = r.get('Appearance', '')
            if not GIG_TAB.match(tab) or is_unknown(r.get('Song Title')) or r.get('Master row'):
                continue
            seen.setdefault(f"{r['Artist']} – {r['Song Title']}", []).append(tab)
        no_master = [f'{s} ({", ".join(sorted(set(t), key=lambda x: -int(GIG_TAB.match(x)[1])))})'
                     for s, t in seen.items()]
    except Exception as e:  # the report is still useful without this section
        error = f'Could not read the links sheet ({e}).'
    return no_id, no_master, error


def main():
    old_dir = Path(sys.argv[1])
    new_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path('data/source')
    old_names, new_names = tab_names(old_dir), tab_names(new_dir)
    by_number = lambda item: -int(GIG_TAB.match(item[1])[1])

    body, total = [], 0
    for file, tab in sorted(new_names.items(), key=by_number):
        new = tracks(new_dir / file)
        if file not in old_names or not (old_dir / file).exists():
            body.append(f'### {tab}\n\nNew tab, {len(new)} tracks.\n')
            total += len(new)
            continue
        groups = compare(tracks(old_dir / file), new, tab)
        if not any(groups.values()):
            continue
        body.append(f'### {tab}\n')
        for label, lines in groups.items():
            if lines:
                total += len(lines)
                body.append(f'**{label} ({len(lines)})**\n\n' + '\n'.join(f'- {l}' for l in lines) + '\n')
    for file, tab in old_names.items():
        if file not in new_names:
            body.append(f'### {tab}\n\nTab removed from the spreadsheet.\n')
            total += 1

    no_id, no_master, error = site_gaps(new_dir, new_names)
    print(f'CHANGES: {total}')
    print('## Changes in the spreadsheet of truth\n')
    print('\n'.join(body) if body else 'No track changes this period.\n')
    print('## What the site is missing\n')
    print(f'**Identified tracks with no Unique ID ({sum(no_id.values())})** — not on their gig page '
          'at all until the community places them. New ones are marked above.\n')
    print('\n'.join(f'- {show}: {n}' for show, n in no_id.items()) or '- None', end='\n\n')
    if error:
        print(error)
    else:
        print(f'**Setlist songs with no Master Songs row ({len(no_master)})** — not on the All songs '
              'page. Run *Setlist tools → Add new songs to Master Songs*, or add the spelling to a '
              "row's *Also matches* column.\n")
        print('\n'.join(f'- {l}' for l in no_master) or '- None')


main()
