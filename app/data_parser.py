import pandas as pd
from database import add_transactions_df
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent
IMPORT_FILE = str(BASE_DIR / "data" / "import.csv")

df = pd.read_csv(IMPORT_FILE)

add_transactions_df(df)

print("Import zakończony sukcesem!")
