# ac-sdk

A modern, open-source editor for Assetto Corsa models: import FBX, set up materials and nodes, and export `.kn5` files the game loads. It can also open and edit existing `.kn5` files. Think of it as a replacement for the old ksEditor from the official SDK.

**Status: early development.** The core library works (KN5 read/write, FBX import, FBX → KN5 conversion); the editor UI is in progress. See [HANDOFF.md](HANDOFF.md) for the current state.

## Requirements

Python 3.11 or newer.

```sh
pip install -r requirements.txt
```

## Using the library

```python
from acsdk import fbx, convert, kn5

scene = fbx.load('car.fbx')
model, notes = convert.scene_to_kn5(scene)
kn5.write(model, 'car.kn5')
```

## Credits

The KN5 layout follows [kn5-converter](https://github.com/RaduMC/kn5-converter) and [blender-assetto-corsa-tools](https://github.com/moppius/blender-assetto-corsa-tools). Related project: [acmm-gui](https://github.com/BloodyPlay/acmm-gui), a mod manager built on [acmm](https://github.com/philippkosarev/acmm) by Philipp Kosarev.

## License

GPL-2.0.
