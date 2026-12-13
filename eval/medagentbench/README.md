# Evaluation - MedAgentBench

This directory contains a script to evaluate MedGov-AI under the [MedAgentBench](https://stanfordmlgroup.github.io/projects/medagentbench/) benchmark.
This benchmark contains 300 tasks that evaluate interaction with a foreign FHIR server.
MedAgentBench includes a prepoluated FHIR server for the purposes of this evaluation.

MedAgentBench was designed to evaluate models, and not orchestrator solutions like MedGov-AI.
MedAgentBench includes dedicated functions for interaction with an FHIR server, built purposefully for the benchmark tasks.
On the other hand, MedGov-AI uses the FHIR MCP server.
Still, it is possible to reuse the task dataset and most of the evaluation code.
The evaluation script required adaptation since it assumes tool calls are structured as GET/POST requests, not as JSON tool calls, and has other assumptions regarding the payload of tool calls.
The changes are described in [Modifications](#modifications).

The file `output_v2_gemini_3_5_flash_lite.json` contains benchmark results for the `test_data_v2.json` task dataset with the `gemini-3.5-flash-lite` model.

## Running

The `main.py` script runs the MedAgentBench tasks via MedGov-AI.
It performs automatic configuration of the FHIR MCP server if it is not yet configured.
The script was built assuming Python `3.14.10`.

Below are the minimum required steps to test MedGov-AI with MedAgentBench.
The example commands assume a Unix shell.

1. Ensure the MedAgentBench FHIR server is running

```sh
sudo docker network create medgov
docker run -p 8080:8080 --name medagentbench --net medgov jyxsu6/medagentbench:3fb83d7ed71c5476f9eb6212bd440a909ef7505922bbc757dc488a8fc0701966
```

2. Ensure the FHIR MCP server is running, connected to the MedAgentBench FHIR server

```sh
docker run --env-file .env -e FHIR_SERVER_BASE_URL=http://medagentbench:8080/fhir -p 8000:8000 --name fhir-mcp-server --net medgov fhir-mcp-server
```

3. Ensure MedGov-AI is running (see [RUN.md](../../RUN.md))

> [!NOTE]
> For the tests of `output_v2_gemini_3_5_flash_lite.json`, the following environment variables were set for the orchestrator.
> Out of these, it is important that `PROMPT_INCLUDE_CONTEXT_TODAY` is `false` to ensure that the context does not include multiple references to the date of today, as some of the benchmark tasks already include that context.
> ```sh
> GEMINI_MINIMUM_REQUEST_INTERVAL_SECONDS=20
> GEMINI_SEED=42
> PROMPT_INCLUDE_CONTEXT_TODAY=false
> MCP_SERVER_AUTO_REFRESH_TOOLS=false
> TIMEOUT_LLM_CLIENT_GENERATE_CONTENT=600
> TIMEOUT_LLM_CLIENT_SEND_MULTIPLE_FUNCTION_RESPONSES=600
> TIMEOUT_LLM_CLIENT_SEND_FUNCTION_RESPONSE=600
> ```

4. Obtain the evaluation script `refsol.py` from [here](https://stanfordmedicine.app.box.com/s/fizv0unyjgkb1r3a83rfn5p3dc673uho), and move it to this directory

5. Apply the patch `refsol.py.patch` to `refsol.py`

```sh
patch --input refsol.py.patch refsol.py
```

6. Extract the `utils.py` module that `refsol.py` uses from the [MedAgentBench repository](https://github.com/stanfordmlgroup/MedAgentBench.git)

```sh
curl -O https://raw.githubusercontent.com/stanfordmlgroup/MedAgentBench/99260117137b09f04837a8c18d18a1107efa55ae/src/server/tasks/medagentbench/utils.py
```

7. Extract the task set (`test_data_v1.json` or `test_data_v2.json`) from the [MedAgentBench repository](https://github.com/stanfordmlgroup/MedAgentBench.git)

```sh
# 100 tasks (10 categories x 10 tasks)
curl -O https://raw.githubusercontent.com/stanfordmlgroup/MedAgentBench/99260117137b09f04837a8c18d18a1107efa55ae/data/medagentbench/test_data_v1.json
# 300 tasks (10 categories x 30 tasks)
curl -O https://raw.githubusercontent.com/stanfordmlgroup/MedAgentBench/99260117137b09f04837a8c18d18a1107efa55ae/data/medagentbench/test_data_v2.json
```

8. Execute the `main.py` script for a task set. `AUTH_TOKEN` should be the auth token of the user to be considered on the MedGov-AI API requests

```sh
python3 main.py \
    --auth <AUTH_TOKEN> \
    --test-data test_data_v2.json \
    --output output.json
```

See `python3 main.py --help` for other arguments.

> [!TIP]
> If you face errors when running, e.g. errors during conversion from the MedGov-AI run format to the MedAgentBench run format, you may run `main.py` with `--retry-failed` to retry runs with errors.
> Possible errors that may happen are 429 errors in which the cloud LLM provider's rate limit has been exceeded, and 503 when the cloud LLM provider is facing activity spikes and cannot fulfill the request.

> [!TIP]
> The task dataset is divided into query tasks (GET requests) and action tasks (POST requests).
> Using `jq`, you can filter the task dataset to these types of tasks.
> 
> To produce the subset of query-related tasks, you may run:
> ```sh
> jq '[.[] | select(.id | startswith("task1_") or startswith("task2_") or startswith("task4_") or startswith("task6_") or startswith("task7_"))]' test_data_v2.json > test_data_v2_query.json
> ```
> 
> To produce the subset of action-related tasks, you may run:
> ```sh
> jq '[.[] | select(.id | startswith("task3_") or startswith("task5_") or startswith("task8_") or startswith("task9_") or startswith("task10_"))]' test_data_v2.json > test_data_v2_action.json
> ```

### Examples

Running until no more failures:

```sh
python3 main.py \
    --test-data test_data_v2.json \
    --output output_v2_gemini_3_5_flash_lite.json \
    --auth <AUTH_TOKEN> \
    --model gemini-3.5-flash-lite \
    --interval 5 \
    --retry-failed
```

Using the existing run results, convert and evaluate them:

```sh
python3 main.py \
    --test-data test_data_v2.json \
    --output output_v2_gemini_3_5_flash_lite.json \
    --skip-run-tasks \
    --force-convert \
    --force-evaluate
```

## Modifications

### Evaluation script

The evaluation script has the following modifications:

| Logic | Before | After | Reason |
| - | - | - | - |
| Is a model message a resource creation request | `POST` is present in the message | Message is a call for the `fhir.create` tool | Different tool schemas |
| Is a resource creation request successful | The response contains `POST request accepted` | The response is an `fhir.create` tool call response without errors in the payload | Different tool schemas |
| In task 1, is the coding correct | `system` must be `http://hl7.org/fhir/observation-category` | `system` must be `http://terminology.hl7.org/CodeSystem/observation-category` | Link was outdated (404) |
| In task 1, is the code correct | `code` must be `{'text': 'BP'}` | `code`'s `text` must be `BP` | Structure check is too strict |
| Result checking | JSON must match exactly | JSON must match exactly OR solution may be contained in response | For lenient result checking. You can choose which to use under `check_result` |

### Prompt

The MedAgentBench prompt had to be changed since the tool schemas and workflow completion condition are different.
The prompt is included in the `main.py` file, and it is a slightly adapted version of MedAgentBench's prompt, with some indications regarding tool call structure to align with the expected structure in the evalutation script.
This is necessary since, unlike MedAgentBench's tool selection, the FHIR MCP server's tools are generic and apply to multiple resource types.
