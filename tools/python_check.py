"""Print the absolute interpreter path only when the desktop app can run."""
import sys

if sys.version_info >= (3, 10):
    import tkinter
    import numpy
    from PIL import Image, ImageTk
    if hasattr(Image, "Resampling"):
        print(sys.executable)
