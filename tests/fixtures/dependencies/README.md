# Fixed metadata-parser material

`pip-25.0.1-py3-none-any.whl` is the unchanged official pip wheel bundled by
[CPython 3.12.16 at commit 2c2462afc5d978d31f3d073001fc202d269917ff](https://github.com/python/cpython/tree/2c2462afc5d978d31f3d073001fc202d269917ff/Lib/ensurepip/_bundled).

- Size: 1,841,526 bytes.
- SHA-256: `c46efd13b6aa8279f33f2864459c8ce587ea6a1a59ee20de055868d8f7688f7f`.
- Vendored PyPA packaging: 24.2.
- The wheel's original pip and vendored-library license files are retained.

It was copied byte-for-byte from the already source-bound private-runtime
candidate in run 46649829705; the copied wheel's size and full digest were
independently checked. A same-version wheel with different bytes is rejected.
Tests and the material validator use only its vendored packaging parser in an
isolated standard-library child. They do not install pip or import any proposed
application/dependency wheel. This fixture does not confer Windows, application
installation, publisher authenticity or clean-machine qualification.
