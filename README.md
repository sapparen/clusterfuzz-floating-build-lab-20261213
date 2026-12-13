# ClusterFuzz floating PyPI build-tool lab

This researcher-controlled workflow reproduces the unversioned `pip install
build --user` release path against a loopback package index. A benign builder is
selected first. The same command later selects a higher supplier-controlled
builder that replaces the wheel and sdist passed to a synthetic PyPI upload
sink.

No Google repository, PyPI project, production credential, or third party is
modified.
