# Example: Run Code
# Endpoint: WSS /v1/sprites/{name}/exec

import os

from sprites import SpritesClient

token = os.environ["SPRITE_TOKEN"]
sprite_name = os.environ["SPRITE_NAME"]

client = SpritesClient(token)
sprite = client.sprite(sprite_name)

# The value of the last expression comes back as `result`
run = sprite.run_code("import math\nprint('computing')\nmath.sqrt(2)")
print(run.stdout)  # 'computing\n'
print(run.result)  # '1.4142135623730951'

# Code that raises returns `error` and the traceback in `stderr`
failed = sprite.run_code("[1, 2, 3].at(10).toFixed()", "javascript")
print(failed.error)  # RunCodeError(name='TypeError', value="Cannot read properties of undefined ...")
print(failed.exit_code)  # 1
