import json

from app.species.schemas import WorkerResult


class SpeciesCatalog:
    def __init__(self, directory):
        names = json.loads((directory / "species_name_index.json").read_text())
        region = json.loads((directory / "denmark_candidates.json").read_text())
        self.names = {row["scientific_name"].casefold(): row for row in names}
        self.region = {}
        for row in region["records"]:
            key = row["SpecCode"]
            presence = row["CurrentPresence"]
            if self.region.get(key) != "present":
                self.region[key] = presence
        self.version = region["metadata"]["version"]

    def normalize(self, raw):
        checked = WorkerResult.model_validate(raw)
        output = checked.model_dump()
        observation = output.pop("observation")
        output.update(observation)
        output["status"] = "experimental_unverified"
        output["context"] = {"region": "Denmark", "basis": "user_assumption", "depth": "unknown"}
        output["corpus"] = {"name": "FishBase", "version": self.version}
        candidates = []
        seen = set()
        for candidate in observation["candidate_species"]:
            key = candidate["scientific_name"].strip().casefold()
            if key in seen:
                continue
            seen.add(key)
            canonical = self.names.get(key)
            candidate["model_common_name_raw"] = candidate.pop("common_name")
            candidate["common_name"] = canonical.get("common_name") if canonical else None
            candidate["name_verified_in_corpus"] = canonical is not None
            candidate["fishbase_id"] = canonical["fishbase_id"] if canonical else None
            candidate["source_url"] = None
            candidate["denmark_record"] = "unverified"
            if canonical:
                candidate["scientific_name"] = canonical["scientific_name"]
                candidate["source_url"] = "https://www.fishbase.se/summary/" + str(canonical["fishbase_id"])
                candidate["denmark_record"] = self.region.get(canonical["fishbase_id"], "not_in_shortlist")
            candidates.append(candidate)
        output["candidate_species"] = candidates
        return output
