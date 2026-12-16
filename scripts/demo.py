from app.catalog import DATA
from app.mapping import map_event
from app.schemas import Event

if __name__ == "__main__":
    for filename in sorted((DATA / "samples").glob("*.json")):
        if filename.name == "extract-v1.json":
            continue
        event = Event.model_validate_json(filename.read_text(encoding="utf-8"))
        print(filename.name)
        print(map_event(event, "rules").model_dump_json(indent=2))
