.PHONY: quickstart test demo collect-tech collect-finance collect-geo setup clean

quickstart:
	bash scripts/quickstart.sh

test:
	python3 -B -m unittest discover -s tests -v

demo:
	python3 -B -m pigeon_post.cli demo ./output

collect-tech:
	python3 -B -m pigeon_post.collect_candidates --channel tech --direct-rss | python3 -B -m pigeon_post.ranker --channel tech

collect-finance:
	python3 -B -m pigeon_post.collect_candidates --channel finance | python3 -B -m pigeon_post.ranker --channel finance

collect-geo:
	python3 -B -m pigeon_post.collect_candidates --channel geopolitics | python3 -B -m pigeon_post.ranker --channel geopolitics

setup:
	python3 -B scripts/setup_feishu.py

clean:
	rm -rf output/ build/ dist/ *.egg-info .pytest_cache **/__pycache__
