# Third-party notices

## Three.js

The renderer distributes [Three.js](https://github.com/mrdoob/three.js) r160 as `three.module.js`. Copyright 2010–2023 Three.js Authors. See the [MIT license](reelvolve/inference/assets/LICENSE.threejs).

## CodeVideoModel

The canvas rendering implementation in [renderer.py](reelvolve/inference/renderer.py) is adapted from [CodeVideoModel](https://github.com/code-video-model/CodeVideoModel). Reelvolve adds scene snapshots, repeated seek checks, camera recording and a separate scene library. See the [Apache License 2.0](reelvolve/inference/assets/LICENSE.CodeVideoModel).

The optional H3 adapter invokes a separately installed CodeVideoModel environment. Model weights are obtained separately by the operator.
