from src.config.resources import engine
from src.services import collections as collection_service


def open_collection(case_id, data, user):
    with engine.begin() as db:
        entry, deliveries = collection_service.create(db, case_id, data.parameter, user["username"])
    return {**entry, "scripted_deliveries": deliveries}


def send_copy(collection_id, data, user):
    with engine.begin() as db:
        return collection_service.deliver(db, collection_id, data, user["username"])


def close_collection(collection_id, user):
    with engine.begin() as db:
        return collection_service.seal(db, collection_id, user["username"])


def collection_detail(collection_id):
    with engine.connect() as db:
        return collection_service.detail(db, collection_id)
