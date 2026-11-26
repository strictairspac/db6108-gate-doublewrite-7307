from fastapi import APIRouter, Depends
from fastapi.responses import Response

from src.config.resources import engine
from src.constants.collection_state import CollectionState
from src.controllers.access import identity, operator
from src.controllers.collections import (
    close_collection,
    collection_detail,
    open_collection,
    send_copy,
)
from src.schemas.collections import CollectionInput, DeliveryInput
from src.services import collections as collection_service
from src.utils.serial import canonical_json

router = APIRouter(prefix="/collections", tags=["Collections"])


@router.get("", dependencies=[Depends(identity)])
def list_collections():
    with engine.connect() as db:
        return collection_service.list_entries(db)


@router.post("/case/{case_id}", status_code=201)
def create_collection(case_id: int, form: CollectionInput, user=Depends(operator)):
    return open_collection(case_id, form, user)


@router.get("/{collection_id}", dependencies=[Depends(identity)])
def get_collection(collection_id: int):
    return collection_detail(collection_id)


@router.get("/{collection_id}/deliveries", dependencies=[Depends(identity)])
def delivery_script(collection_id: int):
    with engine.connect() as db:
        return {"deliveries": collection_service.delivery_script(db, collection_id)}


@router.post("/{collection_id}/deliveries", status_code=202)
def deliver_copy(collection_id: int, form: DeliveryInput, user=Depends(operator)):
    return send_copy(collection_id, form, user)


@router.post("/{collection_id}/seal", status_code=201)
def seal_collection(collection_id: int, user=Depends(operator)):
    return close_collection(collection_id, user)


@router.get("/{collection_id}/export", dependencies=[Depends(identity)])
def export_collection(collection_id: int):
    with engine.connect() as db:
        entry = collection_service.get(db, collection_id)
    if entry["status"] != CollectionState.SEALED or entry["snapshot"] is None:
        from fastapi import HTTPException
        raise HTTPException(409, "采集批次封存后才能导出证据")
    payload = {"collection": entry, "snapshot": entry["snapshot"]}
    return Response(canonical_json(payload), media_type="application/json", headers={
        "Content-Disposition": f"attachment; filename=collection-{collection_id}.json",
    })
