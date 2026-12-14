# Installs the published PyPI 0.2.0 sdist (same bytes as the GitHub Release
# v0.2.0 asset). Opt-in isolation,
# policy, retain, and evidence-expansion commands are in that sdist. Default
# backend none does not confine the process.
class Runspecimen < Formula
  include Language::Python::Virtualenv

  desc "Human-approved bounded local runs with provenance receipts"
  homepage "https://runspecimen.darashkevich.com/"
  url "https://files.pythonhosted.org/packages/ac/9a/02522618b1c5fd4e603a4d78b7835c37e0ab85a178c117f329bd148d8331/runspecimen-0.2.0.tar.gz"
  sha256 "5d43b550a94cccb4b6d27e8551ceaad3adccf0a592c2f7ac34eeae9b30fafa15"
  license "Apache-2.0"

  depends_on "python@3.12"

  def install
    virtualenv_install_with_resources
  end

  test do
    assert_match "0.2.0", shell_output("#{bin}/runspecimen --version")
  end
end
