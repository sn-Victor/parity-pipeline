# Copy (or append) to your Maya scripts folder's userSetup.py to load Parity at startup.
from maya import cmds


def _parity_startup():
    import parity_maya
    parity_maya.install_menu()


cmds.evalDeferred(_parity_startup, lowestPriority=True)
