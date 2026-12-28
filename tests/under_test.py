"""Where the code under test is. It runs with the example settings, never with this PC's own."""
import os
from pathlib import Path
import sys

APP = Path(__file__).resolve().parent.parent / 'app'
os.environ['PHONE_SETTINGS'] = str(APP / 'phone-settings.example.json')
sys.path.insert(0, str(APP))
