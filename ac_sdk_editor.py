#! /usr/bin/env python3
"""Starts the ac-sdk editor: python ac_sdk_editor.py [model.fbx|model.kn5]"""
import sys

from acsdk.ui.editor import main

if __name__ == "__main__":
  sys.exit(main())
