BEGIN;

CREATE TABLE spatial_layer_artifact (
  layer_id uuid NOT NULL REFERENCES spatial_layer(id) ON DELETE CASCADE,
  artifact_id uuid NOT NULL REFERENCES source_artifact(id) ON DELETE RESTRICT,
  PRIMARY KEY (layer_id, artifact_id)
);

-- Backfill only artifacts that currently back live features. Historical or
-- sibling-layer artifacts are intentionally excluded.
INSERT INTO spatial_layer_artifact (layer_id, artifact_id)
SELECT DISTINCT feature.layer_id, record.artifact_id
FROM spatial_feature AS feature
JOIN source_record AS record ON record.id = feature.source_record_id
ON CONFLICT DO NOTHING;

COMMIT;
