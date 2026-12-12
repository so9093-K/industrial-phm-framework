"""Commit of a source archive made with ``git archive``.

``.gitattributes`` marks this file ``export-subst``, so ``git archive`` writes the archived commit
over the placeholder below. A Git checkout keeps the placeholder.
"""

REVISION = "$Format:%H$"
