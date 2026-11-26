"""Run by Unreal at editor startup for every Python path entry: adds Tools > Parity."""
try:
    import parity_unreal.menu
    parity_unreal.menu.register()
except Exception as exc:  # never block editor startup
    import unreal
    unreal.log_warning(f"[Parity] menu not registered: {exc}")
