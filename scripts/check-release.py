#!/usr/bin/env python3
"""Validate a signed apt repository index before publishing.

apt parses a Release file as a single deb822 stanza: the first blank line ends
the stanza. Hashes written after a blank line are therefore invisible to apt,
which then rejects the repository with "provides only weak security
information" and disables it.

Checks:
  * no blank lines and no unknown leading whitespace
  * required fields present
  * MD5Sum, SHA1, SHA256 and SHA512 listed, with SHA256 required
  * every listed file exists, with matching size and hashes
  * all four hash sections list the same set of files
  * optional: InRelease payload matches Release, and its signature verifies
"""

import argparse
import hashlib
import os
import subprocess
import sys

HASHES = [('MD5Sum', 'md5'), ('SHA1', 'sha1'), ('SHA256', 'sha256'), ('SHA512', 'sha512')]
REQUIRED_FIELDS = ['Origin', 'Suite', 'Codename', 'Date', 'Architectures', 'Components']
ARMOR_BEGIN = '-----BEGIN PGP SIGNED MESSAGE-----'
ARMOR_SIG = '-----BEGIN PGP SIGNATURE-----'


def read_lines(path):
    with open(path, 'r', encoding='utf-8') as handle:
        return handle.read().split('\n')


def parse_release(path, problems):
    lines = read_lines(path)
    while lines and lines[-1] == '':
        lines.pop()

    fields = {}
    sections = {}
    current = None
    for number, line in enumerate(lines, start=1):
        if line.strip() == '':
            problems.append('{}:{}: blank line ends the deb822 stanza; apt will not '
                            'see the fields below it'.format(path, number))
            current = None
            continue
        if line[0] in ' \t':
            if current is None:
                problems.append('{}:{}: indented line outside a hash section: {!r}'
                                .format(path, number, line))
                continue
            match = line.split()
            if len(match) != 3:
                problems.append('{}:{}: malformed hash entry: {!r}'
                                .format(path, number, line))
                continue
            digest, size, name = match
            sections[current].append((digest, int(size), name))
            continue
        name, _, value = line.partition(':')
        if value == '' and not _:
            problems.append('{}:{}: not a "Field: value" line: {!r}'
                            .format(path, number, line))
            continue
        if name in dict(HASHES):
            current = name
            sections.setdefault(name, [])
            continue
        current = None
        fields[name] = value.strip()

    for field in REQUIRED_FIELDS:
        if field not in fields:
            problems.append('{}: missing required field {!r}'.format(path, field))
    if 'SHA256' not in sections:
        problems.append('{}: missing SHA256 section; apt needs a strong hash'
                        .format(path))

    names = [name for name, _ in HASHES if name in sections]
    if names:
        expected = {name for _, _, name in sections[names[0]]}
        for name in names[1:]:
            listed = {entry[2] for entry in sections[name]}
            if listed != expected:
                problems.append('{}: {} lists a different file set than {}'
                                .format(path, name, names[0]))
    return lines, fields, sections


def check_entries(path, dists_dir, sections, problems):
    algorithms = dict(HASHES)
    for section, entries in sections.items():
        for digest, size, name in entries:
            target = os.path.join(dists_dir, name)
            if not os.path.isfile(target):
                problems.append('{}: {} lists missing file {}'
                                .format(path, section, name))
                continue
            actual_size = os.stat(target).st_size
            if actual_size != size:
                problems.append('{}: {} size mismatch for {} (listed {}, actual {})'
                                .format(path, section, name, size, actual_size))
            hasher = getattr(hashlib, algorithms[section])()
            with open(target, 'rb') as handle:
                for chunk in iter(lambda: handle.read(1 << 20), b''):
                    hasher.update(chunk)
            if hasher.hexdigest() != digest:
                problems.append('{}: {} hash mismatch for {}'
                                .format(path, section, name))


def clearsigned_payload(path):
    lines = read_lines(path)
    if not lines or lines[0] != ARMOR_BEGIN:
        return None
    body = []
    in_body = False
    for line in lines[1:]:
        if not in_body:
            if line == '':
                in_body = True
            continue
        if line == ARMOR_SIG:
            break
        body.append(line[2:] if line.startswith('- ') else line)
    return '\n'.join(body).rstrip('\n')


def check_inrelease(inrelease, release_lines, problems, verify):
    payload = clearsigned_payload(inrelease)
    if payload is None:
        problems.append('{}: not a clearsigned file'.format(inrelease))
        return
    expected = '\n'.join(release_lines).rstrip('\n')
    if payload.rstrip('\n') != expected:
        problems.append('{}: signed payload differs from Release'.format(inrelease))
    if verify:
        result = subprocess.run(['gpg', '--batch', '--verify', inrelease],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                universal_newlines=True)
        if result.returncode != 0:
            problems.append('{}: signature check failed: {}'
                            .format(inrelease, result.stdout.strip()))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('distribution', help='path to the distribution directory, '
                        'for example docs/dists/stable')
    parser.add_argument('--inrelease', action='store_true',
                        help='also check InRelease against Release')
    parser.add_argument('--verify-signature', action='store_true',
                        help='with --inrelease, also run gpg --verify')
    args = parser.parse_args()

    dists_dir = os.path.abspath(args.distribution)
    problems = []

    release = os.path.join(dists_dir, 'Release')
    if not os.path.isfile(release):
        sys.exit('error: {} not found'.format(release))

    lines, _fields, sections = parse_release(release, problems)
    check_entries(release, dists_dir, sections, problems)

    if args.inrelease:
        inrelease = os.path.join(dists_dir, 'InRelease')
        if not os.path.isfile(inrelease):
            problems.append('{} missing'.format(inrelease))
        else:
            check_inrelease(inrelease, lines, problems, args.verify_signature)

    for problem in problems:
        print('error: {}'.format(problem))
    if problems:
        sys.exit('{} problem(s) found; repository index is not safe to publish'
                 .format(len(problems)))
    print('{}: OK'.format(dists_dir))


if __name__ == '__main__':
    main()
