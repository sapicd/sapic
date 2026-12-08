# sapic v2 — 常用命令入口
#
# 约定：
#   - 后端在 server/，包名 sapic（本地包，不发布 PyPI、也不安装；依赖走 server/requirements/）
#   - 命令均在 server/ 下执行，cwd 已在 sys.path，直接 import sapic，无需 pip install
#   - 前端在 web/，独立 yarn 工程（make 会自动检测/安装 yarn）
#   - 变量可在命令行覆盖，如 make dev PORT=8080

PY ?= $(shell [ -x $(CURDIR)/.venv/bin/python ] && echo $(CURDIR)/.venv/bin/python || echo python3)
YARN ?= yarn
SERVER_DIR ?= server
REQ_DIR ?= $(SERVER_DIR)/requirements
FLASK_APP ?= sapic
HOST ?= 0.0.0.0
PORT ?= 9514
WEB_HOST ?= 127.0.0.1
WEB_ALLOWED_HOSTS ?=
WORKERS ?= 4
U ?= admin
P ?=

export FLASK_APP

.DEFAULT_GOAL := help
.PHONY: help setup install-prod config upgrade create-admin test dev serve scheduler \
	web-dev web-build docs docs-en clean ensure-yarn docker compose-up

help:
	@echo "安装"
	@echo "  setup          安装开发依赖（后端 dev.txt + 前端 yarn install）"
	@echo "  install-prod   安装生产部署依赖 ($(REQ_DIR)/prod.txt)"
	@echo ""
	@echo "后端（均在 $(SERVER_DIR)/ 下执行，本地包无需安装）"
	@echo "  dev            启动开发服务器 (HOST=$(HOST) PORT=$(PORT)，改代码自动重载)"
	@echo "  serve          gunicorn 前台运行 (WORKERS=$(WORKERS) -k gevent)"
	@echo "  scheduler      前台跑后台任务（清理/审核；需先 sapic_scheduler=0 让 web 让位）"
	@echo "  config         打印当前生效配置"
	@echo "  upgrade        建表 / 增量迁移"
	@echo "  create-admin   创建管理员 (U=$(U) P=密码)"
	@echo "  test           运行后端测试 (pytest)"
	@echo ""
	@echo "前端"
	@echo "  web-dev        启动 Vite 开发服务器 ($(WEB_HOST):5173，WEB_HOST=0.0.0.0 可对外监听，"
	@echo "                 WEB_ALLOWED_HOSTS=host1,host2 允许外部域名访问)"
	@echo "  web-build      构建到 web/dist"
	@echo ""
	@echo "文档"
	@echo "  docs           构建中文 Sphinx 文档到 docs/_build/html"
	@echo "  docs-en        构建英文 Sphinx 文档到 docs/_build/html_en"
	@echo ""
	@echo "容器"
	@echo "  docker         构建镜像 sapic:local（多阶段，含前端构建）"
	@echo "  compose-up     启动 compose 编排 (S 可选：会话密钥)"
	@echo ""
	@echo "清理"
	@echo "  clean          清理缓存与构建产物"

setup: ensure-yarn
	$(PY) -m pip install -r $(REQ_DIR)/dev.txt
	cd web && $(YARN) install

install-prod:
	$(PY) -m pip install -r $(REQ_DIR)/prod.txt

# 确保 yarn 可用：优先 corepack，失败再回退到 npm 全局安装
ensure-yarn:
	@command -v $(YARN) >/dev/null 2>&1 || { \
		echo ">> 未检测到 yarn，尝试 corepack 自动安装..."; \
		corepack enable >/dev/null 2>&1 || npm install -g yarn; \
	}

config:
	cd $(SERVER_DIR) && $(PY) -c "import json; from sapic.basis.conf import load_config; print(json.dumps(load_config(), indent=2, ensure_ascii=False))"

upgrade:
	cd $(SERVER_DIR) && $(PY) -m flask sa upgrade

create-admin:
	@test -n "$(P)" || (echo "用法: make create-admin U=$(U) P='你的密码'"; exit 1)
	cd $(SERVER_DIR) && $(PY) -m flask sa create-admin -u $(U) -p "$(P)"

test:
	cd $(SERVER_DIR) && $(PY) -m pytest -q

# --reload：改后端代码自动重启（不启用交互式调试器，避免监听 0.0.0.0 时暴露）
# sapic_env=dev：开发模式允许使用内置 SECRET_KEY，生产必须显式配置
dev:
	cd $(SERVER_DIR) && sapic_env=dev $(PY) -m flask run --host $(HOST) --port $(PORT) --reload

#: -n sapic：ps 里 master/worker 显示为 `gunicorn: master [sapic]` / `worker [sapic]`，
#: 依赖 prod.txt 里的 setproctitle；没装时 gunicorn 只把它写进 pidfile，不影响启动。
serve:
	cd $(SERVER_DIR) && $(PY) -m gunicorn "sapic:create_app()" -b $(HOST):$(PORT) -w $(WORKERS) -k gevent -n sapic

#: web 进程默认自己起调度器（文件锁选主）；要独立进程跑，先 sapic_scheduler=0。
scheduler:
	cd $(SERVER_DIR) && $(PY) -m flask sa scheduler

web-dev: ensure-yarn
	cd web && WEB_ALLOWED_HOSTS='$(WEB_ALLOWED_HOSTS)' $(YARN) dev --host $(WEB_HOST)

web-build: ensure-yarn
	cd web && $(YARN) build

# Sphinx 文档：依赖只有 sphinx / myst-parser / furo，装在同一个 venv 里即可
docs:
	$(PY) -m pip install -q -r docs/requirements.txt
	#: -E -a 全量重建：toctree 变了不会触发兄弟页面重写，增量构建会让各页侧栏不一致。
	cd docs && $(PY) -m sphinx -b html -W --keep-going -E -a . _build/html
	@echo "中文文档已构建：docs/_build/html/index.html"

docs-en:
	$(PY) -m pip install -q -r docs/requirements.txt
	$(PY) -m sphinx_intl build -d docs/locale
	cd docs && $(PY) -m sphinx -b html -D language=en -W --keep-going -E -a . _build/html_en
	@echo "英文文档已构建：docs/_build/html_en/index.html"

# 容器产物：镜像内已完成前端构建，无需先跑 web-build
docker:
	docker build -t sapic:local .

# S 可选：不传就用内置默认密钥（公网多用户建议传一个随机串）
compose-up:
	SAPIC_SECRET_KEY="$(S)" docker compose up -d

#: web/node_modules/.vite 是 Vite 的依赖预构建缓存，依赖增减后不清会让 dev 直接报 ENOENT。
clean:
	rm -rf .pytest_cache web/dist docs/_build web/node_modules/.vite
	find $(SERVER_DIR)/sapic $(SERVER_DIR)/tests -name '__pycache__' -type d -prune -exec rm -rf {} + 2>/dev/null || true
	find $(SERVER_DIR)/sapic $(SERVER_DIR)/tests -name '*.py[co]' -delete 2>/dev/null || true
