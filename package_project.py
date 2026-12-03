"""Create a source-only submission archive; never include .env, state, keys or Git."""
from pathlib import Path
import zipfile

ROOT=Path(__file__).resolve().parent

def package(destination=None):
    destination=Path(destination or ROOT/'dist'/'bmstu-admission-bot_submission.zip')
    destination.parent.mkdir(parents=True,exist_ok=True)
    files=[*ROOT.glob('*.py'),*ROOT.glob('*.md'),ROOT/'requirements.txt',ROOT/'.env.example',ROOT/'.gitignore',
           *ROOT.glob('data/*.csv'),*ROOT.glob('tests/*.py')]
    allowed={'.md','.csv','.docx','.pdf','.png','.jpg','.jpeg','.dot'}
    files += [p for p in (ROOT/'docs').rglob('*') if p.is_file() and p.suffix.lower() in allowed]
    with zipfile.ZipFile(destination,'w',zipfile.ZIP_DEFLATED) as z:
        for p in sorted(set(files)):
            if p.is_file():z.write(p,Path(ROOT.name)/p.relative_to(ROOT))
    return destination

if __name__=='__main__':print(package())
