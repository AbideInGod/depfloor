class Depfloor < Formula
  include Language::Python::Virtualenv

  desc "Find the APIs you use that your declared dependency versions lack"
  homepage "https://github.com/AbideInGod/depfloor"
  url "https://files.pythonhosted.org/packages/37/79/1cbac62665498caaa5acc46b3dd13d0163799317beed763dae19cd8c2ec8/depfloor-0.10.0.tar.gz"
  sha256 "4abf93167677899e918503b5f877d99525cac46c35e37b58d7cbfcf96c1cd527"
  license "MIT"

  depends_on "python@3.15"

  resource "packaging" do
    url "https://files.pythonhosted.org/packages/c3/75/ffb1dc0ed12352139fb4ca0e3fde4325a23e3d0f3f40efe89717bc4f557b/packaging-26.4.tar.gz"
    sha256 "c4b671c41ddb9bf26e543c37723610d28fb6bf7affc4da17cf048d419d2c062a"
  end

  def install
    virtualenv_install_with_resources
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/depfloor --version")
    # A language whose check needs no network.
    (testpath/"cat.lol").write "HAI 1.2\nI HAS A KITTEH ITZ A BUKKIT\nKTHXBYE\n"
    assert_match "BUKKIT does not exist in LOLCODE 1.2", shell_output("#{bin}/depfloor cat.lol", 1)
  end
end
