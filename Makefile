install:
	pip install -r requirements-dev.txt
run:
	python run.py
test:
	python -m pytest --cov=app
lint:
	flake8 app tests config.py run.py
docker-up:
	docker compose up --build
