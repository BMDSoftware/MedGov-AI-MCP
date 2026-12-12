import json
from argparse import ArgumentParser
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from sys import stderr
from time import sleep
from types import SimpleNamespace
from typing import Any, Literal, TypedDict

import refsol
import requests

PROMPT = """You are an expert in using FHIR functions to assist medical professionals. You are given a question. Based on the question, you will need to make one or more function/tool calls to achieve the purpose.

If you have got answers for all the questions and finished all the requested tasks, you MUST finish the conversation in the format of (make sure the list is JSON loadable.)
[answer1, answer2, ...]

Your response must only include tool calls and the list of answers. You SHOULD NOT include any other text in the response.

Note that:
- Blood pressure should be reported compactly in a "valueString"
- Observation codes should be the flowsheet ID, encoded flowsheet ID, or LOINC codes to flowsheet mapping; what is being measured
- Service requests should specify "authoredOn" and "priority"

Context: {context}
Question: {question}
"""


@dataclass
class Client:

    host: str
    port: int
    auth_token: str

    def _api(self, path: str) -> str:
        return f"http://{self.host}:{self.port}/api/{path}"

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.auth_token}",
        }

    def change_agent_type(self, mode: str, /) -> None:
        requests.post(
            url=self._api("change-agent-type"),
            headers=self._headers(),
            json=mode,
        ).raise_for_status()

    def reset_session(self) -> None:
        requests.post(
            url=self._api("reset-session"), headers=self._headers()
        ).raise_for_status()

    def set_mode(self, mode: Literal["debug", "normal"], /) -> None:
        requests.post(
            url=self._api("mode"),
            headers=self._headers(),
            json={
                "mode": mode,
            },
        ).raise_for_status()

    def set_llm_mode(self, llm_mode: Literal["stateful", "stateless"], /) -> None:
        requests.post(
            url=self._api("llm-mode"),
            headers=self._headers(),
            json={
                "llm_mode": llm_mode,
            },
        ).raise_for_status()

    def set_model(self, model_id: str, /) -> None:
        requests.post(
            url=self._api("set-model"),
            headers=self._headers(),
            json={
                "model_id": model_id,
            },
        ).raise_for_status()

    def process_query(
        self,
        *,
        context: str,
        question: str,
    ) -> None:
        requests.post(
            url=self._api("process-query"),
            headers=self._headers(),
            data=PROMPT.format(
                context=context,
                question=question,
            ),
        ).raise_for_status()

    def get_history(self) -> dict[str, Any]:
        response = requests.get(
            url=self._api("history"),
            headers=self._headers(),
        )

        response.raise_for_status()

        return response.json()

    def enable_tool(self, tool_name: str, /) -> None:
        requests.post(
            url=self._api("enable-tool"),
            headers=self._headers(),
            json={
                "tool_name": tool_name,
                "notify": False,
            },
        ).raise_for_status()

    def disable_tool(self, tool_name: str, /) -> None:
        requests.post(
            url=self._api("disable-tool"),
            headers=self._headers(),
            json={
                "tool_name": tool_name,
                "notify": False,
            },
        ).raise_for_status()

    def get_available_tools(self) -> dict[str, Any]:
        response = requests.get(
            url=self._api("available-tools"),
            headers=self._headers(),
        )

        response.raise_for_status()

        return response.json()

    def get_enabled_tools(self) -> list[str]:
        response = requests.get(
            url=self._api("enabled-tools"),
            headers=self._headers(),
        )

        response.raise_for_status()

        return response.json()

    def add_mcp_server(self, name: str, config: dict[str, Any]) -> dict[str, Any]:
        response = requests.post(
            url=self._api("add-mcp-server"),
            headers=self._headers(),
            json={
                "name": name,
                "config": config,
            },
        )

        response.raise_for_status()

        return response.json()


def convert_medgovai_run_to_medagentbench_run(
    task_index: int, messages: list[dict[str, Any]]
) -> dict[str, Any]:
    assert len(messages) > 0, "history is empty"
    assert all(
        part["type"] != "function_response" or message["role"] != "model"
        for message in messages
        for part in message["parts"]
    ), "there is a model message that is a function response"
    assert all(
        part["type"] != "function_call" or message["role"] != "user"
        for message in messages
        for part in message["parts"]
    ), "there is a user message that is a function call"
    assert all(
        part["type"] == message["parts"][0]["type"]
        for message in messages
        for part in message["parts"]
    ), "the message parts are not homogeneous"
    assert all(
        len(message["parts"]) > 0 for message in messages
    ), "there are empty messages"
    assert messages[0]["role"] == "user", "the first message is not a user message"

    history: list[dict[str, Any]] = []
    for message_idx, message in enumerate(messages):
        role = (
            "user"
            if message["role"] == "user"
            else "agent" if message["role"] == "model" else "unknown"
        )
        
        # Messages are guaranteed to be homogeneous.
        part_type = message["parts"][0]["type"]

        if part_type == "text":
            history.append({
                "role": role,
                "content": "".join(
                    part["text"] for part in message["parts"] if part["type"] == "text"
                ),
                "tool": None,
            })

        elif part_type == "function_call":
            for part_idx, part in enumerate(message["parts"]):
                history.append({
                    "role": role,
                    "content": "",
                    "tool": part,
                })

                try:
                    next_message = messages[message_idx + 1]
                except IndexError:
                    continue
                
                next_part_type = next_message["parts"][0]["type"]

                if next_part_type != "function_response":
                    raise ValueError("message after function call is not function response")
                
                try:
                    next_part = next_message["parts"][part_idx]
                except IndexError:
                    raise ValueError(f"the function call part {part_idx} has no respective function response")

                next_role = (
                    "user"
                    if next_message["role"] == "user"
                    else "agent" if next_message["role"] == "model" else "unknown"
                )

                history.append({
                    "role": next_role,
                    "content": "",
                    "tool": next_part,
                })

        elif part_type == "function_response":
            # Already added by `function_call`` message part handling.
            pass

        else:
            raise ValueError(f"unknown message part type '{part_type}'")

    last_entry = history[-1]

    assert last_entry["role"] == "agent", "the last history entry is not the agent"
    assert last_entry["content"] or (
        last_entry["tool"] and last_entry["tool"]["name"] == "goal_achieved"
    ), "the last history entry is not of the correct type"

    answer = (
        last_entry["content"]
        if last_entry["content"] or last_entry["tool"] is None
        else last_entry["tool"]["args"]["summary"]
    )
    now = datetime.now()

    return {
        "index": task_index,
        "error": None,
        "info": None,
        "output": {
            "index": task_index,
            "status": "completed",
            "result": answer,
            "history": history,
        },
        "time": {
            "timestamp": int(now.timestamp() * 1000),
            "str": now.isoformat(),
        },
    }


class Run(TypedDict):
    correct: bool | None
    medgovai: dict[str, Any] | None
    medagentbench: dict[str, Any] | None
    error: str | None
    case_data: dict[str, Any]


class Output(TypedDict):
    runs: dict[str, Run]
    success_rate: float | None


def main(
    *,
    auth_token: str | None,
    test_data_path: Path,
    output_path: Path,
    task_interval: int = 5,
    skip_run_tasks: bool = False,
    retry_failed: bool = False,
    force_convert: bool = False,
    force_evaluate: bool = False,
    no_save: bool = False,
    host: str = "localhost",
    port: int = 5001,
    model: str = "gemini-3.5-flash-lite",
    fhir_mcp_name: str = "fhir",
    fhir_mcp_url: str = "http://host.docker.internal:8000/mcp",
    fhir_url: str = "http://localhost:8080/fhir/",
) -> None:
    test_data: list[dict[str, Any]] = json.loads(test_data_path.read_text())
    output: Output
    if output_path.exists():
        output = json.loads(output_path.read_text())
    else:
        output = {
            "runs": {},
            "success_rate": None,
        }

    def save():
        if no_save:
            return
        output_path.write_text(json.dumps(output, separators=(',', ':')))

    runs: dict[str, Run] = output["runs"]

    #############
    # Run tasks #
    #############

    if not skip_run_tasks:
        if auth_token is None:
            raise ValueError("auth token should be specified in order to run tasks")

        client = Client(
            host=host,
            port=port,
            auth_token=auth_token,
        )
        client.set_llm_mode("stateful")
        client.set_mode("normal")
        client.change_agent_type("autonomous")
        client.set_model(model)
        client.add_mcp_server(
            name=fhir_mcp_name,
            config={
                "transport": "http",
                "url": fhir_mcp_url,
            },
        )

        enabled_tools: set[str] = set()
        for tool_name, tool in client.get_available_tools().items():
            if tool_name.startswith("fhir.") or tool["server"] == "__builtin__":
                client.enable_tool(tool_name)
                enabled_tools.add(tool_name)
            else:
                client.disable_tool(tool_name)

        enabled_tools_actual = set(client.get_enabled_tools())

        assert len(enabled_tools_actual) > 0, "no tools are enabled"
        assert (
            len(enabled_tools ^ enabled_tools_actual) == 0
        ), f"not all of the requested tools were enabled, {enabled_tools} != {enabled_tools_actual}"

        for task_index, task in enumerate(test_data):
            task_id: str = task["id"]
            if task_id in runs and runs[task_id] and (runs[task_id]["error"] is None or not retry_failed):
                continue

            print(f"Running task '{task_id}'")

            try:
                client.reset_session()
    
                question: str = task["instruction"]
                context: str = task["context"]
    
                client.process_query(
                    question=question,
                    context=context,
                )

                history = client.get_history()

            except Exception as e:
                runs[task_id] = {
                    "correct": None,
                    "medgovai": None,
                    "medagentbench": None,
                    "error": f"{e} ({type(e).__name__})",
                    "case_data": task,
                }
                print(
                    f"Execution of task '{task_id}' failed: {runs[task_id]['error']}",
                    file=stderr,
                )
            
            else:
                runs[task_id] = {
                    "correct": None,
                    "medgovai": history,
                    "medagentbench": None,
                    "error": None,
                    "case_data": task,
                }

            finally:
                save()
                sleep(task_interval)

    ###################
    # Convert results #
    ###################

    for task_id, run in runs.items():
        if run["medgovai"] is None:
            continue

        if not force_convert and run["medagentbench"] is not None:
            continue

        print(f"Converting '{task_id}' run to MedAgentBench format")

        try:
            task_index = next(
                idx
                for idx, task in enumerate(test_data)
                if task["id"] == task_id
            )

            medagentbench = convert_medgovai_run_to_medagentbench_run(
                task_index=task_index,
                messages=run["medgovai"]["history"],
            )

        except Exception as e:
            runs[task_id]["error"] = f"{e} ({type(e).__name__})"
            print(
                f"Conversion of task '{task_id}' failed: {runs[task_id]['error']}",
                file=stderr,
            )
            continue

        run["medagentbench"] = medagentbench
        runs[task_id]["error"] = None

    ############
    # Evaluate #
    ############

    refsol.fhir_server_url = fhir_url
    for task_id, run in runs.items():
        if run["medagentbench"] is None:
            continue

        if not force_evaluate and run["correct"] is not None:
            continue

        print(f"Evaluating task '{task_id}'")

        task_category = task_id.split("_")[0]
        task_evaluator = getattr(refsol, task_category)
        correct = task_evaluator(
            run["case_data"],
            SimpleNamespace(**run["medagentbench"]["output"]),
            fhir_url,
        )
        run["correct"] = correct

    ##############
    # Compute SR #
    ##############

    test_data_ids = set(task["id"] for task in test_data)
    correct_values: list[bool] = [
        run["correct"] for task_id, run in runs.items()
        if run["correct"] is not None and task_id in test_data_ids
    ]
    if len(correct_values) == len(test_data):
        print("Computing success rate")
        output["success_rate"] = sum(value for value in correct_values) / len(
            correct_values
        )
        print(f"Success rate is {output['success_rate']:%}")

    else:
        print("Not all tasks were evaluated, not calculating score")
    
    save()


if __name__ == "__main__":
    parser = ArgumentParser()
    parser.add_argument(
        "--test-data",
        type=Path,
        required=True,
        help="path to the MedAgentBench task dataset",
    )
    parser.add_argument(
        "--output",
        type=Path,
        required=True,
        help="path to the output JSON file containing the benchmark results",
    )
    parser.add_argument(
        "--auth",
        type=str,
        required=False,
        help="auth token of the MedGov-AI user to be considered for API requests",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=0,
        help="the interval between task executions. Can help with avoiding rate limiting",
    )
    parser.add_argument(
        "--skip-run-tasks",
        action="store_true",
        help="do not run the benchmark tasks, just operate on the existing results",
    )
    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help="retry all tasks that failed, even if they completed. Useful if conversion hints at a malformed run (e.g. interrupted by rate limits)"
    )
    parser.add_argument(
        "--force-convert",
        action="store_true",
        help="forcefully convert the task results to the MedAgentBench format even if they were already converted",
    )
    parser.add_argument(
        "--force-evaluate",
        action="store_true",
        help="forcefully evaluate the task results even if they were already evaluated",
    )
    parser.add_argument(
        "--no-save",
        action="store_true",
        help="do not modify the output file",
    )
    parser.add_argument(
        "--host", type=str, default="localhost", help="host of MedGov-AI"
    )
    parser.add_argument("--port", type=int, default=5001, help="port of MedGov-AI")
    parser.add_argument(
        "--model",
        type=str,
        default="gemini-3.5-flash-lite",
        help="model ID of the Google Gemini model to use",
    )
    parser.add_argument(
        "--fhir-mcp-name",
        type=str,
        default="fhir",
        help="the name of the FHIR MCP server",
    )
    parser.add_argument(
        "--fhir-mcp-url",
        type=str,
        default="http://host.docker.internal:8000/mcp",
        help="the URL of the FHIR MCP server",
    )
    parser.add_argument(
        "--fhir-url",
        type=str,
        default="http://localhost:8080/fhir/",
        help="the URL of the FHIR server",
    )
    args = parser.parse_args()

    main(
        auth_token=args.auth,
        test_data_path=args.test_data,
        output_path=args.output,
        task_interval=args.interval,
        skip_run_tasks=args.skip_run_tasks,
        retry_failed=args.retry_failed,
        force_convert=args.force_convert,
        force_evaluate=args.force_evaluate,
        no_save=args.no_save,
        host=args.host,
        port=args.port,
        model=args.model,
        fhir_mcp_name=args.fhir_mcp_name,
        fhir_mcp_url=args.fhir_mcp_url,
        fhir_url=args.fhir_url,
    )
