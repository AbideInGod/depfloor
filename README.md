<h1 align="center">depfloor</h1>

<p align="center"><strong>Find the APIs that your dependency versions don't support, in 22 languages.</strong></p>

<p align="center"><img src="https://raw.githubusercontent.com/AbideInGod/depfloor/main/docs/demo.gif" alt="A terminal: depfloor finds two APIs that are newer than the declared versions, and uvx depfloor --fix raises them" width="820"></p>

<p align="center">
  <code>Python</code> &nbsp; <code>JavaScript</code> &nbsp; <code>TypeScript</code> &nbsp; <code>PHP</code> &nbsp; <code>Rust</code> &nbsp; <code>Go</code> &nbsp; <code>Java</code> &nbsp; <code>C#</code> &nbsp; <code>Kotlin</code> &nbsp; <code>Ruby</code> &nbsp; <code>Dart</code> &nbsp; <code>Swift</code> &nbsp; <code>C</code> &nbsp; <code>C++</code> &nbsp; <code>Scala</code> &nbsp; <code>Clojure</code> &nbsp; <code>Elixir</code> &nbsp; <code>Erlang</code> &nbsp; <code>R</code> &nbsp; <code>Julia</code> &nbsp; <code>Lua</code> &nbsp; <code>Bash</code> &nbsp; <code>Static analysis</code> &nbsp; <code>MIT</code>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> &middot;
  <a href="#example">Example</a> &middot;
  <a href="#upgrade">Before an upgrade</a> &middot;
  <a href="#safe">Safe versions</a> &middot;
  <a href="#pull-requests">Pull requests</a> &middot;
  <a href="#snippet">AI-written code</a> &middot;
  <a href="#diff">Compare versions</a> &middot;
  <a href="#test">Run tests</a> &middot;
  <a href="#why">Why not just…</a> &middot;
  <a href="#javascript">JavaScript</a> &middot;
  <a href="#php">PHP</a> &middot;
  <a href="#ruby">Ruby</a> &middot;
  <a href="#rust">Rust</a> &middot;
  <a href="#dart">Dart</a> &middot;
  <a href="#upgrades">Go, Java and C#</a> &middot;
  <a href="#more">Swift, C++, R and others</a> &middot;
  <a href="#ai">Coding agents</a> &middot;
  <a href="#configuration">Configuration</a> &middot;
  <a href="#accuracy">Accuracy</a> &middot;
  <a href="#contributing">Contributing</a>
</p>

<p>Does your code work with the oldest dependency versions you allow? What about the newest? <strong>depfloor</strong> checks both ends of the range and shows you where an API was added or removed.</p>
<a name="quick-start"></a><h2>Quick start</h2>
<p>Run this with <a href="https://docs.astral.sh/uv/">uv</a> in your project's directory.</p>
<pre><code class="language-bash">uvx depfloor
</code></pre>
<p>To raise the lower bounds that are too low, in the files that declare them, add <code>--fix</code>.</p>
<pre><code class="language-bash">uvx depfloor --fix
</code></pre>
<p>About to upgrade something? See what in your code would break, before you do it.</p>
<pre><code class="language-bash">uvx depfloor@latest upgrade pydantic
</code></pre>
<p>Or try it <a href="https://abideingod.github.io/depfloor/">in your browser</a>, without installing anything: paste some Python, JavaScript, TypeScript, Go or C# and its dependencies. Your code stays in the browser; only the names and versions of the packages go to their registries.</p>
<p>Just want to see it work? Try it on an example with a mistake in it:</p>
<pre><code class="language-bash">git clone --depth 1 https://github.com/AbideInGod/depfloor
uvx depfloor depfloor/examples/javascript
uvx depfloor depfloor/examples/php
uvx depfloor depfloor/examples/ruby
uvx depfloor depfloor/examples/rust
uvx depfloor depfloor/examples/dart
uvx depfloor depfloor/examples/go
uvx depfloor depfloor/examples/java
uvx depfloor depfloor/examples/csharp
uvx depfloor depfloor/examples/swift
uvx depfloor depfloor/examples/cpp
</code></pre>
<p>The directory <code>examples</code> has one for each language.</p>
<p>depfloor needs Python 3.12 or newer, which uv installs if necessary. Your project can target older Python versions, or be written in JavaScript, PHP, Ruby, Rust, Dart, Go, Java, Kotlin, C#, Swift, C, C++, Scala, Clojure, Elixir, Erlang, R, Julia, Lua or Bash.</p>
<p>No Python and no uv? <a href="https://github.com/AbideInGod/depfloor/releases/latest">Each release</a> has programs for Windows and Linux that need neither. Download the one for your system, and run it in your project's directory. <code>SHA256SUMS</code> has their checksums.</p>
<p>It finds your dependencies in <code>[project]</code>, Poetry's table, <code>setup.cfg</code>, <code>setup.py</code> (which it reads without running), <code>requirements.txt</code>, <code>Pipfile</code>, Conda's <code>environment.yml</code>, <code>pixi.toml</code>, <code>package.json</code>, <code>composer.json</code>, <code>Cargo.toml</code>, <code>go.mod</code>, <code>pom.xml</code>, <code>build.gradle</code>, a <code>.csproj</code> file, or one of the files <a href="#more">listed below</a>. It also checks the Python code in Jupyter notebooks. Packages that only Conda has are skipped, as it reads those on PyPI.</p>
<a name="example"></a><h2>Example</h2>
<p>Litestar 2.25.0 declared <code>anyio&gt;=3</code> but imported <code>anyio.Path</code>. Tests on the latest AnyIO can pass while users on 3.0.0 get an import error. Here is one of the 32 findings from that scan.</p>
<pre><code class="language-text">anyio.Path does not exist in anyio 3.0.0, which `&gt;=3` allows; added in 3.3.0
    litestar/file_system.py:6:30
    litestar/stores/file.py:9:19
</code></pre>
<p>If your code requires <code>Path</code>, raise the minimum version in <code>pyproject.toml</code>, or let <code>depfloor --fix</code> do it.</p>
<pre><code class="language-diff">- &quot;anyio&gt;=3&quot;
+ &quot;anyio&gt;=3.3.0&quot;
</code></pre>
<p>To keep supporting older versions, guard the import and provide a fallback.</p>
<details>
<summary><strong>Another Litestar finding and the suggested bounds for the full scan</strong></summary>
<pre><code class="language-text">advanced_alchemy.repository.ModelT does not exist in advanced-alchemy 0.2.2, which `&gt;=0.2.2` allows; added in 0.16.0
    litestar/contrib/sqlalchemy/repository/__init__.py:22:17

Raise these lower bounds, or guard the newer API:
    advanced-alchemy&gt;=0.18.0
    anyio&gt;=3.3.0
    msgspec&gt;=0.18.6
</code></pre>
<p>The first release with one symbol may still lack other APIs the project uses. The suggested bounds account for the full scan.</p>
</details>
<a name="upgrade"></a><h2>Before an upgrade</h2>
<p><code>depfloor upgrade</code> compares the versions in your lock file with the newest releases and lists what your code uses that is gone. Without a lock file, it takes the newest versions that your ranges allow.</p>
<pre><code class="language-text">$ uvx depfloor@latest upgrade httpx
httpx.get(proxies=) no longer exists in httpx 0.29.0; you use 0.24.0; removed in 0.28.0
    src/app/__init__.py:3:24

httpx 0.24.0 -&gt; 0.29.0: 1 problem
</code></pre>
<p>If something else does the same, depfloor names it: "use networkx.to_numpy_array instead". It gets that from the package itself, or says that it is only a guess. Add <code>--notes</code> to also see what the release notes say about it.</p>
<p>Name several packages, or none to check them all. <code>react@19</code> means the newest 19.x. It reads <code>uv.lock</code>, <code>poetry.lock</code>, <code>pdm.lock</code>, <code>Pipfile.lock</code>, <code>pixi.lock</code>, <code>conda-lock.yml</code>, <code>package-lock.json</code>, <code>yarn.lock</code>, <code>pnpm-lock.yaml</code>, <code>bun.lock</code>, <code>composer.lock</code>, <code>Cargo.lock</code> and others. Go modules only get upgrades with the same import path. It does not find changed behavior, so still run your tests.</p>
<p><code>depfloor when</code> tells you in which release something was added or removed, for Python, npm, Rust and PHP packages:</p>
<pre><code class="language-text">$ uvx depfloor@latest when httpx "httpx.get(proxy)"
httpx.get(proxy=) was added in 0.26.0 (0.25.2 does not have it); httpx 0.29.0 has it [PyPI]
</code></pre>
<p><code>depfloor migrate</code> changes your Python code to match: names and keywords that were renamed or moved. It only changes what has one sure replacement, lists the rest for you, and shows the changes first. Add <code>--write</code> to make them, and run your tests afterwards.</p>
<pre><code class="language-text">$ uvx depfloor@latest migrate scipy
-    stats.binom_test(3, 10)
+    stats.binomtest(3, 10)
</code></pre>
<a name="safe"></a><h2>Safe versions and security updates</h2>
<p><code>depfloor safe</code> finds the newest version of each dependency that still has everything your code uses:</p>
<pre><code class="language-text">$ uvx depfloor@latest safe
httpx 0.22.0 -&gt; 0.27.2: as far as you can go; 0.28.0 breaks this:
    httpx.Client(proxies=) (x.py:3)
requests 2.25.0 -&gt; 2.34.2: the newest; has all that you use
</code></pre>
<p><code>depfloor security</code> lists known security holes in the versions that you use, and the lowest version that fixes them without breaking your code:</p>
<pre><code class="language-text">$ uvx depfloor@latest security
httpx 0.22.0 has 1 known security hole:
    CVE-2021-41945 (critical): Improper Input Validation in httpx
    =&gt; 0.23.0 has none of them and has all that your code uses
</code></pre>
<p>It asks <a href="https://osv.dev">osv.dev</a>, which gets the names of your packages, and nothing else. It only looks at your direct dependencies.</p>
<p><code>depfloor age</code> checks a rule for libraries in Python and JavaScript: the oldest version that you allow has been out for at least 12 months, so that others need not have the newest. Change the number with <code>--months</code>, or with <code>min-age-months</code> in <code>[tool.depfloor]</code>.</p>
<a name="pull-requests"></a><h2>Pull requests</h2>
<p>Dependabot and Renovate say which versions are new. depfloor adds a comment that says what they break in your code, and in which lines:</p>
<table>
<thead>
<tr><th>Dependency</th><th>From</th><th>To</th><th>Your code</th></tr>
</thead>
<tbody>
<tr><td><code>react-dom</code></td><td><code>18.3.1</code></td><td><code>19.3.1</code></td><td>❌ 1 problem</td></tr>
</tbody>
</table>
<p>To set it up, run <code>uvx depfloor@latest init --comment</code>. In a workflow of your own, it is <code>comment: true</code> with the permission <code>pull-requests: write</code>. Pull requests from forks cannot get comments; there, the result is on the page of the run. To try it on your computer:</p>
<pre><code class="language-bash">uvx depfloor@latest review --base origin/main
</code></pre>
<a name="snippet"></a><h2>Check code that an AI wrote</h2>
<p>AI models sometimes make up packages and functions. <code>depfloor snippet</code> looks up each one that some Python, JavaScript or TypeScript uses, without running it:</p>
<pre><code class="language-text">$ uvx depfloor@latest snippet code.ts
line 1: react.useStat does not exist in react 19.3.1, nor in any other release that was looked at, so it may be made up; did you mean react.useState?
line 3: npm has no package react-super-magic-hooks-xyz, so it may be made up
</code></pre>
<p>In Python, the package of a module can have any name. So if PyPI has none that fits, depfloor says that it does not know the module, and exits with 2. It also warns about packages that are only a few weeks old, as attackers register names that AI models make up. Use <code>-</code> to pipe code in, and <code>--path</code> to look at the versions that a project uses. <a href="#ai">AI assistants</a> can call it before they show you the code.</p>
<a name="views"></a><h2>More ways to see the results</h2>
<ul>
<li><code>depfloor watch</code> checks again whenever you change a file, and once an hour for new releases.</li>
<li><code>depfloor view</code> shows the results on the whole screen of the terminal, with the code of each place. Go through them with the arrow keys.</li>
<li><code>--html report.html</code> writes a web page that you can send to others. It loads nothing from the internet.</li>
<li><code>--sarif depfloor.sarif</code> writes a file for GitHub's Security tab, and other tools that read SARIF. The GitHub action does this with <code>security-tab: true</code>.</li>
</ul>
<a name="warnings"></a><h2>Warnings: what may break later</h2>
<p>Some things work today, but not for long. depfloor lists them as warnings:</p>
<ul>
<li><strong>Deprecated names</strong> that you use: what the newest release of a Python, npm or Java package says will go away, with its advice.</li>
<li><strong>Packages that you import, but do not list.</strong> They are only there because another package needs them, and vanish when it no longer does. This is for Python and npm.</li>
</ul>
<pre><code class="language-text">warning: urllib3 is imported, but not in the list of dependencies
    httpie/client.py:12:8
</code></pre>
<p>In Python, a name that is in none of the allowed versions is a warning, too, such as one that was removed long ago.</p>
<p>Warnings do not make the check fail, unless you add <code>--strict</code>.</p>
<a name="diff"></a><h2>Compare two versions of a package</h2>
<p><code>depfloor diff</code> lists what a Python, npm, Rust or Java package removed, changed and added between two versions:</p>
<pre><code class="language-text">$ uvx depfloor@latest diff click 8.1.7 8.2.0
click: 8.1.7 compared with 8.2.0 [PyPI]

Changed, so that calls that worked fail (9):
  click.Argument.make_metavar: now requires `ctx`
  click.CommandCollection.add_source: no longer takes `multi_cmd`
  ...
</code></pre>
<p>Do you publish a library? Without a package name, it compares your code with your last release and tells you which version number the next one needs. It exits with 1 if something breaks and the number in your project does not say so. <code>--against-git v1.2.0</code> compares with a tag instead. This works for Python and Rust projects, and for JavaScript once the files that you publish are built.</p>
<pre><code class="language-bash">uvx depfloor@latest diff
</code></pre>
<p>It compares names, the parameters of Python functions, and the types in Java methods. It does not compare parameters in JavaScript and Rust, types that only exist in TypeScript, or behavior. It counts what it cannot judge, and lists it with <code>-v</code>. <code>--format markdown</code> is for release notes.</p>
<a name="test"></a><h2>Run your tests with the oldest and newest versions</h2>
<p>For Python projects, <code>depfloor test</code> installs your project twice, with the oldest versions of its dependencies that it allows and with the newest, and runs your tests in both. Your own environment and lock file stay as they are.</p>
<pre><code class="language-bash">uvx depfloor@latest test
uvx depfloor@latest test --python 3.10 --python 3.14 --at django==4.2 -- pytest -x
</code></pre>
<p>This is the only command that installs and runs code: that of your project, its tests and its dependencies. It needs uv.</p>
<a name="why"></a><h2>Why not just…</h2>
<table>
<thead>
<tr>
<th>Instead of depfloor</th>
<th>What to know</th>
</tr>
</thead>
<tbody>
<tr>
<td><strong>Run the tests on the oldest versions?</strong></td>
<td>Do that if you can, for example with <a href="#test"><code>depfloor test</code></a>. It also finds changes in behavior, which depfloor does not. But the tests must reach the line that breaks, and the old releases must still install.</td>
</tr>
<tr>
<td><strong>Ask an AI?</strong></td>
<td>It may remember in which release something was added, or guess. depfloor reads the releases, and says when it is not sure. Agents can <a href="#ai">run it, too</a>, and <a href="#snippet">check their own code</a> with it.</td>
</tr>
<tr>
<td><strong>Use a type checker?</strong></td>
<td>It checks the versions that are installed. Install the oldest ones, and it finds missing names in packages with type hints.</td>
</tr>
<tr>
<td><strong>Use Dependabot or Renovate?</strong></td>
<td>Do, and let depfloor <a href="#pull-requests">comment on their pull requests</a>. They propose newer versions, but do not tell you what those break in your code, or whether the oldest one that you allow still works.</td>
</tr>
<tr>
<td><strong>Use vermin?</strong></td>
<td><a href="https://pypi.org/project/vermin/">vermin</a> finds the oldest Python version that your code needs, not the oldest dependencies.</td>
</tr>
</tbody>
</table>
<a name="what-it-checks"></a><h2>What it checks</h2>
<p>depfloor checks modules, names, class members, keyword arguments, and the methods of objects it can follow, such as <code>client = httpx.Client()</code>. In Python, it also checks whether functions still accept your calls: too many positional arguments, or a new one that is required. By default, it also looks for the release where each change happened.</p>
<table>
<thead>
<tr>
<th>Finding</th>
<th>What it means</th>
</tr>
</thead>
<tbody>
<tr>
<td><strong>Too new</strong></td>
<td>The API exists in the newest allowed release but is missing from the oldest.</td>
</tr>
<tr>
<td><strong>Removed</strong></td>
<td>The API exists in the oldest allowed release but is missing from the newest.</td>
</tr>
<tr>
<td><strong>In between</strong></td>
<td>With <code>--between</code>: both ends agree, but a release between them does not. It looks at the last release of each minor version, up to 40.</td>
</tr>
</tbody>
</table>
<p>depfloor downloads and reads the source of both releases. It never installs, imports, or runs your project or its dependencies, unless you ask it to with <a href="#test"><code>depfloor test</code></a>.</p>
<a name="javascript"></a><h2>JavaScript and TypeScript</h2>
<p>In a directory with a <code>package.json</code>, depfloor checks what you import from npm packages: the packages' files and the names they export. For example, a library that uses hooks but declares <code>"react": "^16.0.0"</code> gets this:</p>
<pre><code class="language-text">react.useState does not exist in react 16.0.0, which `^16.0.0` allows; added in 16.8.0 or earlier
    src/state.ts:2:16
</code></pre>
<p>It also checks the options in calls such as <code>lib.connect({ timeout: 5 })</code>, if it can prove which ones the function reads. Often it cannot, and then it lists them as names that it is not sure about.</p>
<p>If a package comes with type declarations, depfloor checks methods, too: after <code>const client = new Client()</code>, it knows what <code>client.send()</code> is. It only reports a method that no file of the older or newer version mentions.</p>
<p>It reads <code>dependencies</code>, <code>peerDependencies</code> and <code>optionalDependencies</code>. In a monorepo, run it in the directory of each package, or once with <code>--all</code>. Use <code>--language</code> if a directory has both kinds of projects.</p>
<a name="php"></a><h2>PHP</h2>
<p>In a directory with a <code>composer.json</code>, depfloor checks the classes, functions, class constants, static methods and named arguments you use from Composer packages. The example in <code>examples/php</code> declares <code>"monolog/monolog": "^2.0"</code>:</p>
<pre><code class="language-text">Monolog\Handler\SymfonyMailerHandler does not exist in monolog/monolog 2.0.0, which `^2.0` allows; added in 2.6.0
    src/Mail.php:11:20
</code></pre>
<p>It reads the packages in <code>require</code> and the source in <code>autoload</code>. PHP code often asks <code>class_exists()</code> or <code>method_exists()</code> and then uses what is there, so depfloor says nothing about a package in files and classes that depend on such a question, and nothing about any package in a file that asks for a <code>VERSION</code>. It does not check method calls such as <code>$x-&gt;method()</code>, types, or PHP's own functions.</p>
<a name="ruby"></a><h2>Ruby</h2>
<p>In a directory with a <code>.gemspec</code> or a <code>Gemfile</code>, depfloor checks the classes, modules, constants and simple class methods you use from gems. The example in <code>examples/ruby</code> declares <code>"faraday", "~> 2.0"</code>, but <code>Faraday::TooManyRequestsError</code> was added in 2.7.12.</p>
<p>depfloor reads these files without running them, so it skips gems whose name or versions are computed, and gems from git, a path or another source. Ruby can define constants while it runs, so depfloor is often unsure: about names that <code>const_missing</code>, <code>const_set</code>, <code>eval</code> or a C extension may add, and about names that the gem defines in another place. It says nothing about a gem in files that ask for its <code>VERSION</code>, or use <code>defined?</code>, <code>const_defined?</code> or <code>respond_to?</code> on it. It does not check methods of objects, and <code>--fix</code> does not apply. If there is a <code>package.json</code> next to a <code>Gemfile</code>, add <code>--language ruby</code>.</p>
<a name="rust"></a><h2>Rust</h2>
<p>In a directory with a <code>Cargo.toml</code>, depfloor checks the paths you use from crates: modules, items, macros, enum variants and functions such as <code>Type::new</code>. egui 0.38.1, for example, declares <code>profiling = "1.0"</code>:</p>
<pre><code class="language-text">profiling::function_scope does not exist in profiling 1.0.0, which `1.0` allows; added in 1.0.16
    src/context.rs:597:20
</code></pre>
<p>Cargo picks the newest version by default, so this only hurts users whose <code>Cargo.lock</code> has an older one. In a workspace, run depfloor in the directory of each crate. It does not check method calls such as <code>x.method()</code>, features, or signatures.</p>
<a name="dart"></a><h2>Dart and Flutter</h2>
<p>In a directory with a <code>pubspec.yaml</code>, depfloor checks what you use from pub.dev packages: libraries, top-level names, static members, named constructors, enum values, and named arguments if it knows the parameters. The example in <code>examples/dart</code> declares <code>http: ^1.0.0</code>:</p>
<pre><code class="language-text">AbortableRequest of package:http/http.dart does not exist in http 1.0.0, which `^1.0.0` allows; added in 1.5.0
    lib/example.dart:4:24
</code></pre>
<p>It reads <code>dependencies</code> and the code in <code>lib</code> and <code>bin</code>, and leaves out releases that your Dart SDK cannot use. It does not check method calls such as <code>x.method()</code>, Flutter itself, generated files, or packages from Git, paths and other servers. <code>--fix</code> does not change <code>pubspec.yaml</code> yet. To configure it, add <code>depfloor:</code> with <code>ignore</code>, <code>source</code> or <code>exclude</code> to <code>pubspec.yaml</code>.</p>
<a name="upgrades"></a><h2>Go, Java and C#</h2>
<p>The tools of these languages install the version that you name, not the newest, so you notice yourself if it is too low. There, depfloor checks upgrades instead: is what you use still in the newest release of the same major version? You can get that release without asking for it, when another dependency needs it. <code>examples/go</code> uses tablewriter 0.0.5:</p>
<pre><code class="language-text">github.com/olekukonko/tablewriter.ALIGN_LEFT no longer exists in github.com/olekukonko/tablewriter v1.1.5; you use v0.0.5; removed in v1.0.0
    main.go:11:21
</code></pre>
<ul>
<li><strong>Go:</strong> packages, and the functions, types, variables, constants and struct fields in them. Versions 0 and 1 have the same import path, so it compares them, too.</li>
<li><strong>Java:</strong> imported classes and their static members, for direct dependencies from Maven Central in <code>pom.xml</code>, <code>build.gradle</code>, <code>build.gradle.kts</code> and <code>libs.versions.toml</code>. In projects with modules, run it in the directory of each module. Dependencies that a Gradle build only computes are skipped.</li>
<li><strong>C#:</strong> types and their static members, from NuGet packages. Run it on a <code>.csproj</code> file, or in a directory that has one.</li>
</ul>
<p>It does not check methods of objects such as <code>x.method()</code>, signatures, or private packages. It does not read Go tests and dot imports, or profiles of Maven. <code>--fix</code> and <code>--between</code> do not apply.</p>
<p>In Kotlin code, depfloor checks the classes that a file imports, and the static members of those written in Java. It does not check imported functions and properties, or members of Kotlin classes.</p>
<p>Downloads are compared with the hashes that Go's checksum database, Maven Central and NuGet publish; <a href="https://github.com/AbideInGod/depfloor/blob/main/SECURITY.md">SECURITY.md</a> says what happens with other registries.</p>
<a name="more"></a><h2>Swift, C, C++, Scala, Clojure, Elixir, Erlang, R, Julia, Lua and Bash</h2>
<p>These work the same way: run depfloor in the directory of the project.</p>
<table>
<thead>
<tr><th>Language</th><th>Reads</th><th>Packages from</th><th>Checks</th></tr>
</thead>
<tbody>
<tr><td>Swift</td><td><code>Package.swift</code></td><td>GitHub</td><td>imported modules, types, and static members such as <code>Type.name</code></td></tr>
<tr><td>C and C++</td><td><code>conanfile.txt</code>, <code>conanfile.py</code>, <code>vcpkg.json</code>, <code>CMakeLists.txt</code></td><td>GitHub, for about 75 well-known libraries, and those that <code>FetchContent</code> gets from there</td><td>included headers, names that begin with the name of the library, such as <code>curl_easy_init</code>, and names in its namespace</td></tr>
<tr><td>Scala</td><td><code>build.sbt</code>, <code>project/*.scala</code></td><td>Maven Central</td><td>imported classes, traits and objects</td></tr>
<tr><td>Clojure</td><td><code>deps.edn</code>, <code>project.clj</code></td><td>Clojars, Maven Central</td><td>names in required namespaces</td></tr>
<tr><td>Elixir</td><td><code>mix.exs</code></td><td>Hex</td><td>modules, functions, macros and types</td></tr>
<tr><td>Erlang</td><td><code>rebar.config</code></td><td>Hex</td><td>modules and exported functions</td></tr>
<tr><td>R</td><td><code>DESCRIPTION</code>, <code>NAMESPACE</code></td><td>CRAN</td><td><code>package::name</code> and <code>importFrom</code></td></tr>
<tr><td>Julia</td><td><code>Project.toml</code></td><td>the General registry</td><td>names from <code>using</code> and <code>import</code>, and <code>Package.name</code></td></tr>
<tr><td>Lua</td><td><code>*.rockspec</code></td><td>LuaRocks</td><td>modules, and the fields of what <code>require</code> returns</td></tr>
<tr><td>Bash</td><td><code>*.sh</code>, <code>*.bash</code>, scripts that begin with <code>#!</code></td><td></td><td>features that are newer than the Bash a script may get</td></tr>
</tbody>
</table>
<p>For example, <code>examples/cpp</code> declares <code>fmt/[&gt;=9 &lt;11]</code> in its <code>conanfile.txt</code>:</p>
<pre><code class="language-text">fmt::println does not exist in fmt 9.0.0, which `&gt;=9 &lt;11` allows; added in 10.0.0
    src/example.cpp:9:9
</code></pre>
<p>depfloor reads these languages as text and does not compile anything. It only calls a name missing if the release does not even mention it where it would have to be, and is unsure in other cases. It does not check methods of objects, the number of arguments, or whether a name is public. Some limits of single languages:</p>
<ul>
<li><strong>C and C++:</strong> many projects do not say which version of a library they need. Without a version, there is nothing to compare, and depfloor says so. It compares source code, so it does not know which parts of a library your build leaves out. It is unsure if a library has code of its own in git submodules, which downloads from GitHub do not include. A version in <code>vcpkg.json</code> or <code>find_package</code> is taken to allow later ones of the same major version.</li>
<li><strong>Scala and Clojure:</strong> like in Java, each dependency has one version, so depfloor checks upgrades. In Scala, it does not check functions, or members of objects.</li>
<li><strong>Lua:</strong> mods for games such as Roblox or World of Warcraft have no packages from LuaRocks, so there is nothing to compare for them.</li>
<li><strong>Bash:</strong> macOS still comes with Bash 3.2, so that is what a script may get if it says nothing else. If yours needs a newer one, say so in a comment, <code># depfloor: bash &gt;= 4.4</code>, and depfloor holds the script to that. Scripts for <code>sh</code> and other shells are skipped. Where other projects are, scripts are only checked with <code>--language shell</code>.</li>
<li><strong>R:</strong> with <code>import(package)</code>, depfloor cannot see which names come from that package, and says so. It checks <code>package::name</code> and <code>importFrom</code>.</li>
</ul>
<p>To leave out a line, add <code>depfloor: ignore</code> in a comment. The settings <code>ignore</code>, <code>source</code> and <code>exclude</code> are lists in a file <code>depfloor.toml</code> next to the manifest. <code>--fix</code> does not change these manifests yet.</p>
<details>
<summary>And LOLCODE, Whitespace, INTERCAL and Piet</summary>
<p>CAN HAS CHECK? depfloor tells you if a program uses something that is newer than the version it says <code>HAI</code> to.</p>
<pre><code class="language-text">$ uvx depfloor cat.lol
BUKKIT does not exist in LOLCODE 1.2, which `HAI 1.2` allows; added in 1.3
    cat.lol:2:16
</code></pre>
<p>It does the same for two more languages, if a comment says which version a program is for, and tells you the version that it needs if none does:</p>
<ul>
<li><strong>Whitespace</strong> (<code>.ws</code>): the commands copy and slide need 0.3. The comment is <code>Whitespace-0.2</code>, with a hyphen, as a space would be a part of the program.</li>
<li><strong>INTERCAL</strong> (<code>.i</code>): <code>COME FROM</code>, <code>ONCE</code>, <code>MAYBE</code>, <code>CREATE</code> and others, for <code>PLEASE NOTE INTERCAL-72</code> or <code>PLEASE NOTE C-INTERCAL 0.24</code>.</li>
</ul>
<p>A <strong>Piet</strong> program is a picture. There, it finds colours other than Piet's 20, which each interpreter may treat differently. Name a PNG or GIF file, or use <code>--language piet</code> in a directory.</p>
<pre><code class="language-text">$ uvx depfloor depfloor/examples/esoteric/colours.png
#FF8800 is not one of the 20 colours of Piet; what it does depends on the interpreter; #C0C000 is similar
    colours.png:1:33
</code></pre>
</details>
<a name="ai"></a><h2>Coding agents</h2>
<p>An AI model knows which APIs a library has, but often not since which release. In Claude Code, this plugin tells it when to ask depfloor, and lets it do so:</p>
<pre><code class="language-text">/plugin marketplace add AbideInGod/depfloor
/plugin install depfloor@depfloor
</code></pre>
<p>Other tools that support MCP can start the same server. It can read projects, but not change them.</p>
<pre><code class="language-json">{"mcpServers": {"depfloor": {"command": "uvx", "args": ["depfloor@latest", "mcp"]}}}
</code></pre>
<p>Without MCP, add this to <code>AGENTS.md</code>:</p>
<pre><code class="language-markdown">After changing imports or dependencies, run `uvx depfloor@latest --format json`.
Exit code 1 means that a declared version range allows releases without an API we use:
guard the use, or raise the bound with `uvx depfloor@latest --fix`. Exit code 2 is not a pass.
</code></pre>
<a name="configuration"></a><h2>Configuration</h2>
<details>
<summary><strong>Set up GitHub Actions</strong></summary>
<p>This writes a workflow that checks each pull request, and once a week whether new releases break anything:</p>
<pre><code class="language-bash">uvx depfloor@latest init
</code></pre>
<p>Add <code>--tests</code> to run your tests with the oldest and newest versions, <code>--diff</code> to compare your library with its last release, and <code>--updates</code> to get pull requests with new versions from GitHub's Dependabot, <code>--comment</code> for <a href="#pull-requests">comments on pull requests</a>, and <code>--security-tab</code> to show the results in the Security tab, which is free for public repositories. It never overwrites a file.</p>
<p>Or add these steps to a workflow of your own:</p>
<pre><code class="language-yaml">- uses: actions/checkout@v7
- uses: AbideInGod/depfloor@v0.11.0
</code></pre>
<p>If the project is in another directory, or has several languages, say so:</p>
<pre><code class="language-yaml">- uses: AbideInGod/depfloor@v0.11.0
  with:
    path: web
    language: javascript
</code></pre>
<p>With <code>all: true</code>, it checks every project in the repository. With <code>upgrade: true</code>, it reports what breaks with the newest versions, with <code>strict: true</code>, it fails because of warnings, too, and with <code>diff: true</code>, it tells whether your version number is high enough for what changed.</p>
<p>With <code>fix: true</code>, it opens a pull request that raises the lower bounds that are too low, and updates it if it is still open. Allow this under Settings, Actions, General, "Allow GitHub Actions to create and approve pull requests".</p>
<pre><code class="language-yaml">on:
  schedule:
    - cron: "0 6 * * 1"
permissions:
  contents: write
  pull-requests: write
jobs:
  fix:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: AbideInGod/depfloor@v0.11.0
        with:
          fix: true
</code></pre>
</details>
<details>
<summary><strong>Start with a large project: only new problems</strong></summary>
<p>Save what is known now, commit the file, and only see what is added later. The action has an input <code>baseline</code> for it.</p>
<pre><code class="language-bash">uvx depfloor --save-baseline depfloor-baseline.json
uvx depfloor --baseline depfloor-baseline.json
</code></pre>
</details>
<details>
<summary><strong>Set up pre-commit</strong></summary>
<p>Add this entry under <code>repos:</code> in <code>.pre-commit-config.yaml</code> to run depfloor with <a href="https://pre-commit.com">pre-commit</a>.</p>
<pre><code class="language-yaml">- repo: https://github.com/AbideInGod/depfloor
  rev: v0.11.0
  hooks:
    - id: depfloor
</code></pre>
</details>
<details>
<summary><strong>Show a badge</strong></summary>
<p>If your project runs depfloor in CI, you can say so in its README: <a href="https://github.com/AbideInGod/depfloor"><img src="https://img.shields.io/badge/checked_with-depfloor-2a7f62" alt="checked with depfloor"></a></p>
<pre><code class="language-markdown">[![checked with depfloor](https://img.shields.io/badge/checked_with-depfloor-2a7f62)](https://github.com/AbideInGod/depfloor)
</code></pre>
</details>
<details>
<summary><strong>CLI options and exit codes</strong></summary>
<table>
<thead>
<tr>
<th>Option</th>
<th>Effect</th>
</tr>
</thead>
<tbody>
<tr>
<td><code>--fix</code></td>
<td>Raise lower bounds that are too low. It keeps the rest of the file as it is, does not touch upper bounds, and leaves lock files to you.</td>
</tr>
<tr>
<td><code>--language NAME</code></td>
<td>Check <code>python</code>, <code>javascript</code>, <code>php</code>, <code>rust</code>, <code>go</code>, <code>java</code>, <code>csharp</code>, <code>ruby</code>, <code>dart</code>, <code>swift</code>, <code>cpp</code> (also for C), <code>scala</code>, <code>clojure</code>, <code>elixir</code>, <code>erlang</code>, <code>r</code>, <code>julia</code>, <code>lua</code>, <code>shell</code>, <code>lolcode</code>, <code>whitespace</code>, <code>intercal</code> or <code>piet</code>, if a directory has more than one.</td>
</tr>
<tr>
<td><code>--guards</code></td>
<td>Show code to paste that works with both the older and the newer versions, for Python and JavaScript. It changes no files.</td>
</tr>
<tr>
<td><code>--strict</code></td>
<td>Also fail because of warnings.</td>
</tr>
<tr>
<td><code>--summary FILE</code></td>
<td>Add a table in Markdown to a file. The GitHub action does this for the page of each run.</td>
</tr>
<tr>
<td><code>--html FILE</code></td>
<td>Also write the results as a web page.</td>
</tr>
<tr>
<td><code>--sarif FILE</code></td>
<td>Also write them for GitHub's Security tab and other tools that read SARIF.</td>
</tr>
<tr>
<td><code>--notes</code></td>
<td>Show what the release notes say about what was removed. This asks GitHub and the registry.</td>
</tr>
<tr>
<td><code>--all</code></td>
<td>Check every project with packages in the directory and below it.</td>
</tr>
<tr>
<td><code>--baseline FILE</code></td>
<td>Only report what is not in a file that <code>--save-baseline FILE</code> wrote.</td>
</tr>
<tr>
<td><code>--between</code></td>
<td>Also check releases between the oldest and the newest. This downloads more.</td>
</tr>
<tr>
<td><code>--format json</code></td>
<td>Produce machine-readable output for scripts.</td>
</tr>
<tr>
<td><code>--format github</code></td>
<td>Emit annotations for GitHub pull requests.</td>
</tr>
<tr>
<td><code>--no-locate</code></td>
<td>Reduce downloads by skipping the search for the exact release that changed an API.</td>
</tr>
<tr>
<td><code>--index-url URL</code></td>
<td>Use another package index that supports the <a href="https://peps.python.org/pep-0691/">JSON Simple API</a>, or another registry of the same kind as the usual one of the language.</td>
</tr>
<tr>
<td><code>-v</code></td>
<td>List every dependency checked and every use of each symbol.</td>
</tr>
</tbody>
</table>
<p><strong>Exit codes</strong> · <code>0</code> No findings · <code>1</code> Findings reported · <code>2</code> Check could not run</p>
<p>A run that checks nothing never returns a passing result.</p>
</details>
<details>
<summary><strong>Source paths, guards and exceptions</strong></summary>
<p>depfloor recognizes guards such as <code>try</code>/<code>except ImportError</code>, <code>hasattr()</code>, version checks, and <code>TYPE_CHECKING</code>. If the guard lives in a caller, you may need to suppress a finding at the point of use.</p>
<pre><code class="language-python">from lib import new_thing  # depfloor: ignore
</code></pre>
<p>For project-wide settings, edit <code>pyproject.toml</code>.</p>
<pre><code class="language-toml">[tool.depfloor]
ignore = [&quot;lib&quot;, &quot;otherlib.new_thing&quot;]  # Package or exact symbol from the report
source = [&quot;src&quot;]                        # Directories to scan
exclude = [&quot;src/app/_vendor/*&quot;]         # Paths to skip
requirements = [&quot;requirements.txt&quot;]     # Only if depfloor cannot read your dependencies
min-age-months = 12                     # For `depfloor age`
</code></pre>
<p>For JavaScript, the comment is <code>// depfloor: ignore</code>, and the settings <code>ignore</code>, <code>source</code> and <code>exclude</code> go into <code>"depfloor"</code> in <code>package.json</code>. For PHP, it is the same comment, and the settings go into <code>"depfloor"</code> in the <code>"extra"</code> section of <code>composer.json</code>. For Rust, it is the same comment, and the settings go into <code>[package.metadata.depfloor]</code> in <code>Cargo.toml</code>.</p>
<p>The comment is the same in Go, Java and C#. In <code>go.mod</code>, it can also stand behind a requirement, to leave out the module. In Java, the settings are properties such as <code>depfloor.ignore</code>, separated by commas, in <code>pom.xml</code> or <code>gradle.properties</code>. In C#, they are the properties <code>DepfloorIgnore</code>, <code>DepfloorSource</code> and <code>DepfloorExclude</code>, separated by semicolons.</p>
<p>By default, depfloor looks in <code>src/</code> or the package named after your project.</p>
</details>
<a name="accuracy"></a><h2>Accuracy</h2>
<p>depfloor reports a finding only when the source of the releases shows that an API exists at one end of the range and is absent at the other. It does not report cases that it recognizes as uncertain, but says how many there are; <code>--verbose</code> and <code>--format json</code> list them. Unusual code can still fool it, for example an old CommonJS module that passes on a function of another package which adds names to it.</p>
<p>The <a href="https://github.com/AbideInGod/depfloor/blob/main/benchmarks/accuracy.py">accuracy benchmark</a> covers <strong>29 projects</strong> and <strong>23 dependency packages</strong>. The benchmark separately installs old and new releases and asks Python to verify the results.</p>
<table>
<thead>
<tr>
<th>Benchmark outcome</th>
<th style="text-align: right;">Count</th>
</tr>
</thead>
<tbody>
<tr>
<td>Findings confirmed by Python</td>
<td style="text-align: right;"><strong>276</strong></td>
</tr>
<tr>
<td>Incorrect findings</td>
<td style="text-align: right;"><strong>0</strong></td>
</tr>
<tr>
<td>Real incompatibilities missed</td>
<td style="text-align: right;"><strong>20</strong></td>
</tr>
<tr>
<td>Cases Python could not verify</td>
<td style="text-align: right;"><strong>2,269</strong></td>
</tr>
</tbody>
</table>
<p>The rules were improved while looking at these packages, so expect more misses with others. On 22 further packages, the benchmark confirmed 4 findings, contradicted none, and counted 17 as missed. Most cases that Python could not verify are attributes of objects, which the benchmark cannot create.</p>
<p>The same benchmark asks Python whether whole calls still work, in the way that <code>inspect.signature()</code> sees it. It confirmed 117 calls that depfloor reports, contradicted none, and counted 67 as missed.</p>
<p>For JavaScript, <a href="https://github.com/AbideInGod/depfloor/blob/main/benchmarks/javascript.py">another benchmark</a> asks Node.js about every name that an old and the newest release of 44 npm packages export (3 of them would not load). It confirmed 1,117 changes and counted 683 as missed, mostly in CommonJS packages, where any code can add exports and depfloor is careful. It also counts 6 as false, all about default exports: there, depfloor was unsure about one of the two releases, so it would not have reported them. On 50 further packages, the same script counted 702 confirmed, 312 missed and 5 false, for the same reason. We looked at some of those while improving the rules, too, so expect more misses elsewhere.</p>
<p>For Rust, <a href="https://github.com/AbideInGod/depfloor/blob/main/benchmarks/rust.py">a third benchmark</a> asks about 34,313 public names that docs.rs lists for the newest releases of 115 crates. depfloor found 85% of them, was unsure about 15%, and called none missing. This shows that it does not deny what exists. It does not measure how many changes between releases it misses.</p>
<p>For PHP, <a href="https://github.com/AbideInGod/depfloor/blob/main/benchmarks/php.py">a fourth benchmark</a> asks about every name that an independent parser finds in an old and the newest release of 58 Composer packages. Of 270,054 names, depfloor found 99.8%, was unsure about 415, and called none missing. Of 103,304 names that only one of the two releases has, it called 72% missing from the other and was unsure about 25%; the rest are still there in another way, such as through a parent class. In 121 PHP packages it reported three problems. We checked them by hand: all three names really are missing at the lower bound.</p>
<p>For Go, Java and C#, we asked about names that newest releases do have: <a href="https://github.com/AbideInGod/depfloor/blob/main/benchmarks/golang.py">159,634 names</a> that an independent parser finds in 48 Go modules, 214,786 names from the documentation in 37 NuGet packages, and 185,737 that depfloor itself lists in 33 Java libraries, as we had no second source there. It called none of them missing. In 94 open-source Go projects it found 54 removed names, in 15 of them, and we confirmed each in the source of both versions. In Java and C# projects, findings are rare.</p>
<p>Some older releases could no longer be imported on the Python version used for verification. Unverified cases count as neither successes nor failures.</p>
<p><strong>A clean scan cannot guarantee compatibility.</strong> An API can change behavior without changing its name.</p>
<details>
<summary>What else can a scan miss?</summary>
<ul>
<li>Methods of objects that come from somewhere else, such as a parameter without a type.</li>
<li>Many names in compiled modules, and names created at runtime.</li>
<li>In JavaScript: most options, properties of objects, types, many names in CommonJS packages, and imports after unusual text in JSX.</li>
<li>In PHP: methods of objects, types, attributes, and everything about a package in files that ask which version it is.</li>
<li>In Rust: methods of values, signatures, and what macros of other crates create.</li>
<li>In Go, Java and C#: methods of objects, and whatever a new major version removes.</li>
<li>Dependencies without a lower bound, which depfloor lists as skipped.</li>
<li>Dependencies that a <code>setup.py</code> computes. depfloor reports an error or lists them as skipped.</li>
<li>Changes that affect only intermediate releases, unless you use <code>--between</code>.</li>
</ul>
</details>
<a name="contributing"></a><h2>Contributing</h2>
<p>Did depfloor report something wrong, or miss a problem? A small code sample, the dependency range, and the output you expected make it easier to reproduce.</p>
<p><a href="https://github.com/AbideInGod/depfloor/blob/main/CONTRIBUTING.md">Read the contributing guide</a> · <a href="https://github.com/AbideInGod/depfloor/issues/new/choose">Report an issue</a></p>
<p>Released under the <strong>MIT License</strong>.</p>
