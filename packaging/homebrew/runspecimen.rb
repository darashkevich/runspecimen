# Installs published PyPI 0.2.0rc17 sdist until the post-publish 0.2.0 digest
# bump (do not invent checksums in the stable prep PR). Opt-in isolation,
# policy, retain, and evidence-expansion commands are in that sdist. Default
# backend none does not confine the process.
class Runspecimen < Formula
  include Language::Python::Virtualenv

  desc "Human-approved bounded local runs with provenance receipts"
  homepage "https://runspecimen.darashkevich.com/"
  url "https://files.pythonhosted.org/packages/34/ce/607d540c30fd807efcbe0a27108899d882d1af75e9b7f1cd14b1b4c4e4c1/runspecimen-0.2.0rc17.tar.gz"
  sha256 "b2a18a0041757b5dbecc0924aea45049cfa3ade0dd612e0ab0912fd00bdafbfe"
  license "Apache-2.0"

  depends_on "python@3.12"

  def install
    virtualenv_install_with_resources
  end

  test do
    assert_match "0.2.0rc17", shell_output("#{bin}/runspecimen --version")
  end
end
