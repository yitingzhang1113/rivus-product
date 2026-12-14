"""Rivus conversational research platform."""

# This package is contributed to by BOTH repositories: public scaffolding lives
# here (or below it), private alpha ships from the private repo at the same
# package path. extend_path makes __path__ every matching directory instead of
# one, and it must be on EVERY package from the top down: extend_path searches
# the PARENT package's __path__, not sys.path, so a gap anywhere in the chain
# leaves the private modules unreachable. Verified by scripts/build_split.py.
__path__ = __import__("pkgutil").extend_path(__path__, __name__)
