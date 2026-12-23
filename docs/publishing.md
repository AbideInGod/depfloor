# Publishing the extension, the npm package and the Homebrew formula

You need no programming for this, only a browser and, twice, a terminal. The three parts do not depend on each other: do them in any order, or only some of them.

Two rules:

- **Never paste a password or token into a chat, a file or an issue.** Type it only into the website or the terminal that asks for it. The steps below are chosen so that you need no token at all.
- Do this after the version of depfloor that they use is on [PyPI](https://pypi.org/project/depfloor/). For what is here now, that is 0.11.0, which is there.

To open a terminal on Windows: press the Windows key, type `powershell`, press Enter. "The depfloor folder" below is the folder with this project. To get a fresh copy, open <https://github.com/AbideInGod/depfloor>, click **Code**, then **Download ZIP**, and extract it. In the terminal, type `cd`, a space, drag the folder into the window, and press Enter.

## 1. The VS Code extension

### Make the file

In the terminal, in the depfloor folder:

```console
uv run --no-project editors/vscode/package.py
```

It prints the name of the file it made: `depfloor-0.1.0.vsix`, in the depfloor folder.

Try it before you publish it: in VS Code, open the Extensions view (Ctrl+Shift+X), click **…** at its top, choose **Install from VSIX…**, and pick the file. Open the folder `examples/javascript` and trust it. After a while, `index.js` should have a warning about `react.useId`.

### VS Code Marketplace

1. Open <https://marketplace.visualstudio.com/manage> and sign in with a Microsoft account. If you have none, the page lets you create one.
2. Click **Create publisher**. As **ID**, enter `AbideInGod`. It cannot be changed later. As **Name**, enter what people should see, for example `AbideInGod`. Leave the rest empty and click **Create**.
3. If that ID is taken, choose another one. Then open `editors/vscode/package.json` in a text editor, replace `AbideInGod` in the line with `"publisher"` by the ID you chose, save, and make the file again.
4. On the page of your publisher, click **New extension**, then **Visual Studio Code**. Drag the `.vsix` file into the box and click **Upload**.
5. The page says that it is verifying. This usually takes some minutes. You also get an e-mail if something is wrong.

Its page is then `https://marketplace.visualstudio.com/items?itemName=AbideInGod.depfloor`.

### Open VSX

Editors such as VSCodium and Cursor get their extensions from there, not from Microsoft.

1. Create an account at <https://accounts.eclipse.org/user/register>. Enter your GitHub username in the form: it must be the account you use in the next step.
2. Open <https://open-vsx.org> and log in with GitHub.
3. Click your picture, then **Settings**. In your profile, choose **Log in with Eclipse** and allow it. Then click **Show Publisher Agreement**, read it, and accept it if you agree.
4. In the settings, open **Namespaces** and create one with the same name as your publisher ID: `AbideInGod`.
5. Click **Publish** at the top of the site and drop the same `.vsix` file there.

The extension may show a note that the namespace is not verified. The site links to how to claim it; that is optional.

### A new version

Raise `"version"` in `editors/vscode/package.json` and add a line to its `CHANGELOG.md`. If depfloor itself has a new version, change `TOOL_VERSION` in `editors/vscode/depfloor.js`, too. Make the file again. On the Marketplace, click **…** next to the extension, then **Update**. On Open VSX, repeat step 5.

## 2. The npm package

npm has no upload button, so this needs Node.js.

1. Create an account at <https://www.npmjs.com/signup> and confirm the e-mail.
2. Turn on two-factor authentication, which npm requires for publishing: click your picture, **Account**, then look for **Two-Factor Authentication** and follow the steps. Keep the recovery codes somewhere safe.
3. Install Node.js from <https://nodejs.org>: take the version marked LTS and click through the installer. Open a new terminal afterwards.
4. In the terminal, in the depfloor folder:

   ```console
   cd npm
   npm.cmd login
   ```

   Press Enter when it asks. Your browser opens: log in there, then return to the terminal. (On macOS and Linux, type `npm` in place of `npm.cmd`.)
5. Look at what would be published. It should list four files: `LICENSE`, `README.md`, `bin/depfloor.js` and `package.json`.

   ```console
   npm.cmd publish --dry-run
   ```

6. Publish it. The browser may ask you to confirm once more.

   ```console
   npm.cmd publish
   ```

7. Check it: after `cd ..`, `npx.cmd depfloor --version` prints the version, and <https://www.npmjs.com/package/depfloor> shows the page.

A published version can never be replaced, only followed by a new one. For a new version of depfloor, wait until it is on PyPI, change `"version"` in `npm/package.json` to the same number, and repeat steps 4 to 7.

## 3. The Homebrew tap

A tap is a GitHub repository whose name starts with `homebrew-`. It needs no other account.

1. Open <https://github.com/new>. As the name, enter `homebrew-depfloor`. Choose **Public**, turn on **Add README**, and click **Create repository**.
2. In the new repository, click **Add file**, then **Create new file**. As the name, type `Formula/depfloor.rb`; the slash makes the folder.
3. Open [`packaging/homebrew/depfloor.rb`](../packaging/homebrew/depfloor.rb), click the button **Copy raw file**, and paste it into the new file.
4. Click **Commit changes…**, then **Commit changes**.

People can now install it on macOS and Linux:

```console
brew install AbideInGod/depfloor/depfloor
```

If you know someone with a Mac, ask them to try that and `brew test depfloor` before you announce it.

For a new version, wait until it is on PyPI, then in the depfloor folder run:

```console
uv run --no-project packaging/homebrew/update.py
```

It changes `packaging/homebrew/depfloor.rb`. In the repository `homebrew-depfloor`, open `Formula/depfloor.rb`, click the pencil, replace everything with the new content, and commit.

## Programs that need no Python

These are for Windows and Linux, and need no clicks: when you publish a release on GitHub, the workflow **Binaries** makes them and attaches them to the release, with a file `SHA256SUMS`. To try it without a release, open **Actions**, **Binaries**, **Run workflow**, and leave the branch `main`: it then only makes and tests them.

They are not signed with a certificate from Microsoft, which costs money, so Windows may warn people who download them with a browser.
