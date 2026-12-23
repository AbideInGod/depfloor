class Depfloor < Formula
  include Language::Python::Virtualenv

  desc "Find the APIs you use that your declared dependency versions lack"
  homepage "https://github.com/AbideInGod/depfloor"
  url "https://files.pythonhosted.org/packages/59/c7/406dab458acea7587cab35ee612f5484c0b07e384754a52e4a3976ad2fda/depfloor-0.11.0.tar.gz"
  sha256 "04ac34bfc6ce7ce9ad64d5454d5899ba29a2e258395b87f7b0b4477c849e8add"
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
