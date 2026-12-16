# Third-party code

polard is licensed under the GNU General Public License v3.0 or later (see [LICENSE](LICENSE)).
These files come from other projects and keep their original MIT license:

| File | From |
|---|---|
| `daemon/protocol.py` | [sweidinger/ha-polar-local](https://github.com/sweidinger/ha-polar-local), `custom_components/polar_local/protocol.py`, unchanged |
| `tools/mqtt_relay.py` | [sweidinger/ha-polar-local](https://github.com/sweidinger/ha-polar-local) |

The camera firmware downloads its ESP-IDF components (`esp32-camera`, `cat_detect`, `mqtt`,
`cjson`, …) from the Espressif component registry at build time; they are not part of this
repository and come with their own licenses (MIT or Apache-2.0).

## MIT License (sweidinger/ha-polar-local)

```
MIT License

Copyright (c) 2026 sweidinger

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
