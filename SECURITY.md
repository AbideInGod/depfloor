# Security

Please report vulnerabilities privately through GitHub's "Report a vulnerability" button
on the Security tab, not in a public issue.

depfloor reads untrusted input: packages from an index and the project being checked.
Its main guarantee is that it never executes, imports, builds or unpacks to disk any of
it. Anything that breaks that guarantee is a vulnerability. So is a package or project
that makes depfloor write outside its cache, accept a file whose hash does not match the
index, or use unreasonable amounts of memory or time.
