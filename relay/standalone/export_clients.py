"""Export a private build tree for one operator-owned relay. No secret belongs in it."""
import argparse
import hashlib
import io
from pathlib import Path, PurePosixPath
import re
import subprocess
import zipfile


_SOURCE = Path(__file__).resolve().parents[2]
_ORIGIN = 'agentx-bridge-7f9cb3.nutmeg-poppy-5938.chatgpt.site'
_INPUTS = ('LICENSE', 'agentx', 'ios', 'requirements-windows.txt', 'pyproject.toml',
           'scripts/Build-Windows.ps1', 'scripts/ios-package.sh')
_CORE = 'ios/AgentX/Core/'


def validate(host, digest, version):
    labels = host.split('.')
    if (len(host) > 253 or len(labels) < 2 or not re.fullmatch('[a-z]{2,63}', labels[-1])
            or not all(re.fullmatch('[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', s) for s in labels)
            or labels[-1] in ('local', 'localhost', 'internal', 'lan')
            or any(host == h or host.endswith('.' + h) for h in ('chatgpt.site', 'ppng.io'))):
        raise ValueError('Supply the lowercase ASCII hostname of your own HTTPS server')
    if not re.fullmatch('[a-f0-9]{64}', digest):
        raise ValueError('Supply the SHA-256 digest file, never a credential')
    if (not re.fullmatch(r'(?:0|[1-9][0-9]{0,4})(?:\.(?:0|[1-9][0-9]{0,4})){2}', version)
            or any(int(v) > 65535 for v in version.split('.'))):
        raise ValueError('Invalid three-component version')


def scope_for(host, digest):
    return hashlib.sha256((host + '/' + digest).encode('ascii')).hexdigest()[:24]


def export(host, digest, version, destination):
    """Use committed files only. Stop if a template no longer matches its release."""
    validate(host, digest, version)
    scope = scope_for(host, digest)
    route = '/v1/remote-' + scope
    raw = subprocess.check_output(
        ['git', 'archive', '--format=zip', 'HEAD', '--', *_INPUTS], cwd=_SOURCE)
    files = {}
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        for item in archive.infolist():
            if item.is_dir():
                continue
            path = PurePosixPath(item.filename)
            mode = item.external_attr >> 16
            if (path.is_absolute() or '..' in path.parts or ':' in item.filename
                    or '\\' in item.filename or mode & 0o170000 == 0o120000
                    or path.name == 'AgentXStreamConsent.bin'):
                raise ValueError('Unexpected source tree')
            files[item.filename] = archive.read(item)

    def edit(path, before, after, times=1):
        body = files[path].decode('utf8').replace('\r\n', '\n')
        if body.count(before) != times:
            raise ValueError(f'Review private build template for {path}')
        files[path] = body.replace(before, after).encode('utf8')

    current = re.search(rb'__version__ = "([0-9.]+)"', files['agentx/__init__.py'])[1].decode()
    if tuple(map(int, version.split('.'))) <= tuple(map(int, current.split('.'))):
        raise ValueError('Select a distinct, higher version than the installed service and source release')
    edit('agentx/__init__.py', f'__version__ = "{current}"', f'__version__ = "{version}"')
    edit('ios/project.yml', f'MARKETING_VERSION: "{current}"', f'MARKETING_VERSION: "{version}"')
    # A generic update would switch origins silently. Private builds are upgraded
    # manually by their maintainer, retaining the Windows fallback slot.
    updates = 'agentx/updates.py'
    body = files[updates].decode('utf8').replace('\r\n', '\n')
    public = body[body.index('async def _latest(client) -> dict | None:'):body.index('async def check() -> dict:')]
    if not public or 'verify_manifest' not in public or public.count('async def ') != 1:
        raise ValueError('Review private update policy')
    edit(updates, public, 'async def _latest(client) -> dict | None:\n    return None\n\n\n')

    # Never forward an old Sites credential to the dedicated server. Both
    # senders check a separate access digest before constructing a request.
    py = 'agentx/relay.py'
    swift = _CORE + 'RemoteRelay.swift'
    edit(py, _ORIGIN, host)
    edit(py, 'OAI-Sites-Authorization', 'Authorization')
    signature = 'async def _post(client, access, endpoint, payload):'
    edit(py, signature, signature + f'''
    if not _TOKEN.fullmatch(access) or not secrets.compare_digest(
            hashlib.sha256(access.encode("ascii")).hexdigest(), "{digest}"):
        raise _SiteError(401)''')
    edit(swift, _ORIGIN, host)
    edit(swift, 'OAI-Sites-Authorization', 'Authorization', 2)
    edit(swift, 'guard validCredential(access) else', 'guard matchesRelay(access) else')
    entry = '    static func configuration() -> URLSessionConfiguration {'
    edit(swift, entry, '''    static func matchesRelay(_ access: String) -> Bool {
        guard validCredential(access) else { return false }
        let digest = SHA256.hash(data: Data(access.utf8)).map { String(format: "%02x", $0) }.joined()
        return digest == "''' + digest + '''"
    }

''' + entry)

    # Keep the same phone pairing, but isolate relay credentials, direct
    # configuration endpoints, and the encrypted recovery QR namespace.
    private = 'agentx/remote.py'
    edit(private, 'AgentX/Sites/' + _ORIGIN, 'AgentX/Private/' + scope)
    edit(private, 'AgentX/Relay/v1/', 'AgentX/PrivatePair/' + scope + '/')
    for name in (private, 'agentx/windows_pair.py', _CORE + 'RoamingSetup.swift',
                 'ios/AgentX/Views/PairingView.swift'):
        edit(name, 'agentx-roam:1:', 'agentx-priv:1:', 3 if name.endswith('PairingView.swift') else 1)
    for name in ('agentx/service.py', _CORE + 'AgentAPI.swift', _CORE + 'AgentStore.swift',
                 _CORE + 'DeviceConnection.swift'):
        edit(name, '"/v1/remote"', '"' + route + '"')
    edit(_CORE + 'RoamingSetup.swift', 'DeviceConnection.validAccess(access), access !=',
         'RemoteRelay.matchesRelay(access), access !=')
    edit(_CORE + 'AgentStore.swift', 'code == "automatic" || DeviceConnection.validAccess(code)',
         'code == "automatic" || RemoteRelay.matchesRelay(code)')
    edit(_CORE + 'AgentStore.swift', 'value != current.token, DeviceConnection.validAccess(value)',
         'value != current.token, RemoteRelay.matchesRelay(value)')
    storage = _CORE + 'DeviceStorage.swift'
    edit(storage, 'return DeviceConnection.validAccess(access)', 'return RemoteRelay.matchesRelay(access)')
    marker = '    var canImportStreamConsent: Bool {'
    edit(storage, marker, '''    private enum CodingKeys: String, CodingKey {
        case device, token, mode, relayOptOut, relayVersion, streamEnabled, pendingStreamOff, streamConsentIssuedAt
        case relayAccess = "private_''' + scope + '''"
    }

''' + marker)
    edit('ios/AgentX/Views/RelaySettings.swift', 'SecureField("专用中继接入码",',
         f'SecureField("{host} 接入码",')
    for name, body in files.items():
        if name.startswith(('agentx/', 'ios/AgentX/')) and (
                _ORIGIN.encode() in body or b'OAI-Sites-Authorization' in body or b'agentx-roam:1:' in body):
            raise ValueError(f'Review unconverted relay reference in {name}')

    destination = Path(destination).resolve()
    if destination.is_relative_to(_SOURCE) and not destination.is_relative_to(_SOURCE / '.scratch'):
        raise ValueError('Keep private builds separate from the release repository')
    destination.mkdir(exist_ok=False)
    for name, body in files.items():
        target = destination / name
        target.parent.mkdir(exist_ok=True, parents=True)
        with target.open('xb') as out:
            out.write(body)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('hostname')
    parser.add_argument('digest_file', type=Path)
    parser.add_argument('version')
    parser.add_argument('destination', type=Path)
    args = parser.parse_args()
    export(args.hostname, args.digest_file.read_text('ascii').strip(), args.version, args.destination)
    print('Private sources exported. Build and sign both clients separately.')
