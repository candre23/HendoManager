from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent.parent/'_shared'))
from legacy_runner import main
if __name__=='__main__':
    try:main(sys.argv)
    except Exception as exc:
        print(f'Plugin error: {exc}',file=sys.stderr)
        raise SystemExit(2)
