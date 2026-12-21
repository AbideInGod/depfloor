<h1 align="center">depfloor</h1>

<p align="center"><strong>Find Python APIs your dependency versions don't support.</strong></p>

<p align="center">
  <code>Python 3.12+</code> &nbsp; <code>Static analysis</code> &nbsp; <code>MIT</code>
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> &middot;
  <a href="#example">Example</a> &middot;
  <a href="#configuration">Configuration</a> &middot;
  <a href="#accuracy">Accuracy</a> &middot;
  <a href="#contributing">Contributing</a>
</p>

<p>Does your code work with the oldest dependency versions you allow? What about the newest? <strong>depfloor</strong> checks both ends of the range and shows you where an API was added or removed.</p>
<a name="quick-start"></a><h2>Quick start</h2>
<p>Run this with <a href="https://docs.astral.sh/uv/">uv</a> in your project's directory.</p>
<pre><code class="language-bash">uvx depfloor
</code></pre>
<p>depfloor needs Python 3.12 or newer. Your project can target older Python versions.</p>
<p>It finds your dependencies in <code>[project]</code>, Poetry's table, <code>setup.cfg</code>, or <code>setup.py</code>, which it reads without running.</p>
<a name="example"></a><h2>Example</h2>
<p>Litestar 2.25.0 declared <code>anyio&gt;=3</code> but imported <code>anyio.Path</code>. Tests on the latest AnyIO can pass while users on 3.0.0 get an import error. Here is one of the 31 findings from that scan.</p>
<pre><code class="language-text">anyio.Path does not exist in anyio 3.0.0, which `&gt;=3` allows; added in 3.3.0
    litestar/file_system.py:6:30
    litestar/stores/file.py:9:19
</code></pre>
<p>If your code requires <code>Path</code>, raise the minimum version in <code>pyproject.toml</code>.</p>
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
<a name="what-it-checks"></a><h2>What it checks</h2>
<p>depfloor checks modules, names, class members, and keyword arguments. By default, it also looks for the release where each change happened.</p>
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
</tbody>
</table>
<p>depfloor downloads and reads the source of both releases. It never installs, imports, or runs your project or its dependencies.</p>
<a name="configuration"></a><h2>Configuration</h2>
<details>
<summary><strong>Set up GitHub Actions</strong></summary>
<p>Add these steps to a workflow job to see findings on pull requests.</p>
<pre><code class="language-yaml">- uses: actions/checkout@v7
- uses: AbideInGod/depfloor@v0.2.0
</code></pre>
</details>
<details>
<summary><strong>Set up pre-commit</strong></summary>
<p>Add this entry under <code>repos:</code> in <code>.pre-commit-config.yaml</code> to run depfloor with <a href="https://pre-commit.com">pre-commit</a>.</p>
<pre><code class="language-yaml">- repo: https://github.com/AbideInGod/depfloor
  rev: v0.2.0
  hooks:
    - id: depfloor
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
<td>Use another package index that supports the <a href="https://peps.python.org/pep-0691/">JSON Simple API</a>.</td>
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
</code></pre>
<p>By default, depfloor looks in <code>src/</code> or the package named after your project.</p>
</details>
<a name="accuracy"></a><h2>Accuracy</h2>
<p>depfloor reports a finding only when it can establish that an API exists at one end of the range and is absent at the other. It skips uncertain cases.</p>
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
<td style="text-align: right;"><strong>243</strong></td>
</tr>
<tr>
<td>Incorrect findings</td>
<td style="text-align: right;"><strong>0</strong></td>
</tr>
<tr>
<td>Real incompatibilities missed</td>
<td style="text-align: right;"><strong>43</strong></td>
</tr>
<tr>
<td>Cases Python could not verify</td>
<td style="text-align: right;"><strong>553</strong></td>
</tr>
</tbody>
</table>
<p>Some older releases could no longer be imported on the Python version used for verification. Unverified cases count as neither successes nor failures.</p>
<p><strong>A clean scan cannot guarantee compatibility.</strong> An API can change behavior without changing its name.</p>
<details>
<summary>What else can a scan miss?</summary>
<ul>
<li>Instance calls such as <code>client = Client(); client.new_method()</code>.</li>
<li>Compiled modules and names created at runtime.</li>
<li>Dependencies without a lower bound, which depfloor lists as skipped.</li>
<li>Dependencies that a <code>setup.py</code> computes. depfloor reports an error or lists them as skipped.</li>
<li>Changes that affect only intermediate releases while both endpoints expose the same API.</li>
</ul>
</details>
<details>
<summary><strong>Testing with uv, type checkers and vermin</strong></summary>
<table>
<thead>
<tr>
<th>To check…</th>
<th>Use</th>
</tr>
</thead>
<tbody>
<tr>
<td>API availability in the oldest and newest allowed releases</td>
<td><strong>depfloor</strong></td>
</tr>
<tr>
<td>Runtime behavior on the oldest direct dependencies</td>
<td><code>uv run --resolution lowest-direct pytest</code> if you use pytest and the releases still install</td>
</tr>
<tr>
<td>Missing names in older packages with type hints</td>
<td>A type checker with those versions installed</td>
</tr>
<tr>
<td>The minimum Python version your code requires</td>
<td><a href="https://pypi.org/project/vermin/">vermin</a></td>
</tr>
</tbody>
</table>
</details>
<a name="contributing"></a><h2>Contributing</h2>
<p>Found a false positive? A small code sample, the dependency range, and the output you expected make it easier to reproduce.</p>
<p><a href="https://github.com/AbideInGod/depfloor/blob/main/CONTRIBUTING.md">Read the contributing guide</a> · <a href="https://github.com/AbideInGod/depfloor/issues">Report an issue</a></p>
<p>Released under the <strong>MIT License</strong>.</p>
