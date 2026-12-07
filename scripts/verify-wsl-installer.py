"""Read-only audit of the pinned Microsoft MSI on the native Windows CI host."""
from pathlib import Path
import argparse
import json
import platform
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'python'))
from windows_system import WSL, powershell, ps_literal, sha256, verified_download


def verify(directory):
    if platform.system() != 'Windows':
        raise RuntimeError('native_windows_audit_required')
    source = verified_download(WSL, Path(directory) / ('wsl.' + WSL['version'] + '.x64.msi'))
    value = powershell(fr"""$ErrorActionPreference='Stop'
$file={ps_literal(source)}
$signature=Get-AuthenticodeSignature -LiteralPath $file
$installer=New-Object -ComObject WindowsInstaller.Installer
$database=$installer.OpenDatabase($file,0)
function Read-Property($name) {{
 $view=$database.OpenView("SELECT Value FROM Property WHERE Property='$name'")
 $view.Execute()
 $record=$view.Fetch()
 if($null -eq $record) {{throw 'missing_msi_property'}}
 $value=$record.StringData(1)
 $view.Close()
 return $value
}}
@{{signature_valid=($signature.Status -eq 'Valid' -and $signature.SignerCertificate.Subject -match 'O=Microsoft Corporation(?:,|$)');version=(Read-Property 'ProductVersion');product=(Read-Property 'ProductCode');manufacturer=(Read-Property 'Manufacturer')}} | ConvertTo-Json -Compress
""")
    if (value.get('signature_valid') is not True or value.get('version') != WSL['version']
            or value.get('product') != WSL['product'] or value.get('manufacturer') != 'Microsoft Corporation'):
        raise RuntimeError('wsl_installer_identity_invalid')
    return {**value, 'sha256': sha256(source), 'source': WSL['url'], 'read_only_audit': True}


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--evidence', type=Path, required=True)
    args = parser.parse_args()
    result = verify(args.directory)
    args.evidence.parent.mkdir(parents=True, exist_ok=True)
    args.evidence.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(result, indent=2))
