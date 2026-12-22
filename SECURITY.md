# Security

Please report vulnerabilities privately through GitHub's "Report a vulnerability" button
on the Security tab, not in a public issue.

depfloor reads untrusted input: packages from an index and the project being checked.
Its main guarantee is that it never executes, imports, builds or unpacks to disk any of
it. Anything that breaks that guarantee is a vulnerability. So is a package or project
that makes depfloor

- write outside its cache (with `--fix`, outside the project's own dependency files),
- show the content of a file outside the project,
- use unreasonable amounts of memory or time, or
- accept a file whose hash does not match the one that the registry published, for the
  registries listed below.

## What is verified

| Registry | Downloads are compared with |
| --- | --- |
| PyPI and other Python indexes | the sha256 in the index |
| npm | the `integrity` or `shasum` in the registry |
| crates.io | the checksum in the index |
| Packagist | the `shasum`, but most packages do not publish one |
| Go, Maven, NuGet | nothing: depfloor trusts what the server sends over HTTPS |

The hashes come from the same registry as the files, so a registry, mirror or proxy that
is hostile can still give wrong answers. To save downloads, depfloor first reads only the
list of files at the end of large wheels, which no hash covers. It uses that list only to
decide whether the project imports the package at all.

Wrong files can lead to wrong answers, but not to executing anything.
