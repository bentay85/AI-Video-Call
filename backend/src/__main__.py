"""Make `python -m src` work; the console script entry point
(`backend`, see pyproject [project.scripts]) and this both call main().
"""

from . import main

if __name__ == "__main__":
    main()
