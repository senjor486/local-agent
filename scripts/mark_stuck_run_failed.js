const dbx = db.getSiblingDB("localagent");
const runId = "10a904e9258245f6ae9d7e3c98277289";
const sessionId = "f015f68f928745179970126ac449b51e";
const message =
  "Interrupted after sandbox ready because runtime network proxy was reconfigured. Please retry the request.";

printjson(
  dbx.local_runs.updateOne(
    { _id: runId },
    {
      $set: {
        status: "failed",
        error: message,
        updated_at: new Date().toISOString(),
        metadata: {
          recovery: false,
          error_code: "runtime_proxy_reconfigured",
          recoverable: true,
        },
      },
    },
  ),
);

printjson(
  dbx.local_sessions.updateOne(
    { _id: sessionId },
    {
      $set: {
        "metadata.task_status": "failed",
        "metadata.task_error": message,
        "metadata.task_error_code": "runtime_proxy_reconfigured",
        "metadata.task_recoverable": true,
      },
    },
  ),
);
