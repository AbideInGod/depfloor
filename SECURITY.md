# Security

Please report vulnerabilities privately through GitHub's "Report a vulnerability" button
on the Security tab, not in a public issue.

depfloor reads untrusted input: packages from an index and the project being checked.
Its main guarantee is that it never executes, imports, builds or unpacks to disk any of
it. The one exception is `depfloor test`, which installs a project and runs its tests, and is
only for projects that you trust. Anything that breaks that guarantee is a vulnerability. So is a package or project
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
| Go | the hash in Go's checksum database, sum.golang.org, and the one in the project's `go.sum` if it has that version |
| Maven | the `.sha256`, else `.sha1`, else `.sha512` file next to the jar or pom |
| NuGet | the `packageHash` in the catalog |
| Hex | the sha256 in the registry |
| Julia's General registry | the tree hash of git in the registry, over all files |
| GitHub, for Swift, C and C++ | nothing: the archive is asked for by the commit of the tag, but GitHub makes it |
| CRAN, LuaRocks and Clojars | nothing that is independent of the file; for Clojars, as for Maven |

If a hash does not match, or cannot be fetched, the file is not used and the check fails.
Files are verified when they are downloaded. The cache keeps them with a hash, to notice
damage; it does not protect against somebody who can write to the cache.

- **Go**: if the checksum database does not know a version or cannot be reached, only a
  hash in `go.sum` is enough. depfloor does not verify the signature of the database, nor
  the proof that a hash is part of its log: it trusts what sum.golang.org sends over HTTPS.
  With another proxy (`--index-url`), the database is never asked, because it is public and
  the names of private modules must not get there. Then only `go.sum` is compared, and new
  versions that it does not have are not verified.
- **Maven**: Maven Central has a `.sha1` for each file, so depfloor refuses files without
  a checksum. It uses files from other registries that have no checksum at all. SHA-1 finds
  damaged and replaced files, but not two files that their author made to have the same hash.
- **NuGet**: nuget.org has a hash for each package, so depfloor refuses packages without
  one. Other feeds need not publish hashes; it uses their packages without verifying them.
  It does not check the signatures inside packages.

Lists of versions, `go.mod` files and other metadata have no such hashes, or depfloor does
not compare them. Except for Go's checksum database and `go.sum`, the hashes come from the
same registry as the files, so a registry, mirror or proxy that is hostile can still give
wrong answers. To save downloads, depfloor first reads only the
list of files at the end of large wheels, which no hash covers. It uses that list only to
decide whether the project imports the package at all.

## What else is asked

- `depfloor security` sends the names of your direct dependencies to `api.osv.dev`, and nothing else.
- `--notes` asks `pypi.org`, `registry.npmjs.org` or `crates.io` for the page of a package, and
  `api.github.com` and `raw.githubusercontent.com` for its release notes. If `GITHUB_TOKEN` or
  `GH_TOKEN` is set, only `api.github.com` gets it.
- `depfloor snippet` and `depfloor age` ask the registry when releases came out.
- The GitHub action writes comments and results with the token of the workflow. In pull requests
  from forks, that token can only read.

Release notes, code and names are text that others wrote. depfloor shows them without what could
control a terminal, a comment, a web page or GitHub Actions.

Wrong files can lead to wrong answers, but not to executing anything.
