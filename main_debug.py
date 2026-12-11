from src.pyappify_notice import mark_pyappify_notice, prepare_pyappify_notice

# 必须在 import ok 之前：ok 模块顶层会导入 pyappify 并读 starting_version
prepare_pyappify_notice()

import ok
from src.config import config

if __name__ == '__main__':
    config = config
    config['debug'] = True
    ok = ok.OK(config)
    ok.start()
    mark_pyappify_notice()
