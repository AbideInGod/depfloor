"""Make the .vsix file of the extension, as `npx @vscode/vsce package` does, without Node."""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

HERE = Path(__file__).parent
FILES = {
    "package.json": "application/json",
    "extension.js": "application/javascript",
    "depfloor.js": "application/javascript",
    "icon.png": "image/png",
    "README.md": "text/markdown",
    "CHANGELOG.md": "text/markdown",
    "LICENSE": "text/plain",
}
ASSETS = {
    "Microsoft.VisualStudio.Code.Manifest": "package.json",
    "Microsoft.VisualStudio.Services.Content.Details": "README.md",
    "Microsoft.VisualStudio.Services.Content.Changelog": "CHANGELOG.md",
    "Microsoft.VisualStudio.Services.Content.License": "LICENSE.txt",
    "Microsoft.VisualStudio.Services.Icons.Default": "icon.png",
}


def packed(name: str) -> str:
    return "LICENSE.txt" if name == "LICENSE" else name  # Every part needs a known suffix.


def manifest(about: dict[str, object]) -> str:
    source = about["repository"]["url"]  # type: ignore[index]
    banner = about["galleryBanner"]
    code, services = "Microsoft.VisualStudio.Code", "Microsoft.VisualStudio.Services"
    properties = {
        f"{code}.Engine": about["engines"]["vscode"],  # type: ignore[index]
        f"{code}.ExtensionDependencies": "",
        f"{code}.ExtensionPack": "",
        f"{code}.ExtensionKind": ",".join(about["extensionKind"]),  # type: ignore[arg-type]
        f"{code}.LocalizedLanguages": "",
        f"{code}.EnabledApiProposals": "",
        f"{code}.ExecutesCode": "true",
        f"{services}.Links.Source": source,
        f"{services}.Links.Getstarted": source,
        f"{services}.Links.GitHub": source,
        f"{services}.Links.Support": about["bugs"]["url"],  # type: ignore[index]
        f"{services}.Links.Learn": about["homepage"],
        f"{services}.Branding.Color": banner["color"],  # type: ignore[index]
        f"{services}.Branding.Theme": banner["theme"],  # type: ignore[index]
        f"{services}.GitHubFlavoredMarkdown": "true",
        f"{services}.Content.Pricing": "Free",
    }
    flags = "Public Preview" if about.get("preview") else "Public"
    lines = [
        '<?xml version="1.0" encoding="utf-8"?>',
        '<PackageManifest Version="2.0.0"'
        ' xmlns="http://schemas.microsoft.com/developer/vsx-schema/2011"'
        ' xmlns:d="http://schemas.microsoft.com/developer/vsx-schema-design/2011">',
        "<Metadata>",
        f'<Identity Language="en-US" Id={quoteattr(str(about["name"]))}'
        f" Version={quoteattr(str(about['version']))}"
        f" Publisher={quoteattr(str(about['publisher']))}/>",
        f"<DisplayName>{escape(str(about['displayName']))}</DisplayName>",
        f'<Description xml:space="preserve">{escape(str(about["description"]))}</Description>',
        f"<Tags>{escape(','.join(about['keywords']))}</Tags>",  # type: ignore[arg-type]
        f"<Categories>{escape(','.join(about['categories']))}</Categories>",  # type: ignore[arg-type]
        f"<GalleryFlags>{flags}</GalleryFlags>",
        "<Properties>",
        *(f'<Property Id="{k}" Value={quoteattr(str(v))}/>' for k, v in properties.items()),
        "</Properties>",
        "<License>extension/LICENSE.txt</License>",
        "<Icon>extension/icon.png</Icon>",
        "</Metadata>",
        '<Installation><InstallationTarget Id="Microsoft.VisualStudio.Code"/></Installation>',
        "<Dependencies/>",
        "<Assets>",
        *(
            f'<Asset Type="{kind}" Path="extension/{name}" Addressable="true"/>'
            for kind, name in ASSETS.items()
        ),
        "</Assets>",
        "</PackageManifest>",
    ]
    return "\n".join(lines) + "\n"


def content_types() -> str:
    types = {Path(packed(name)).suffix: kind for name, kind in FILES.items()}
    types[".vsixmanifest"] = "text/xml"
    entries = "".join(
        f'<Default Extension="{suffix}" ContentType="{kind}"/>'
        for suffix, kind in sorted(types.items())
    )
    return (
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        f"{entries}</Types>\n"
    )


def build(folder: Path) -> Path:
    about = json.loads((HERE / "package.json").read_text(encoding="utf-8"))
    target = folder / f"{about['name']}-{about['version']}.vsix"
    parts = {
        "extension.vsixmanifest": manifest(about).encode(),
        "[Content_Types].xml": content_types().encode(),
        **{f"extension/{packed(name)}": (HERE / name).read_bytes() for name in FILES},
    }
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in parts.items():
            # The same files always give the same package.
            entry = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, data)
    return target


if __name__ == "__main__":
    print(build(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd()))
