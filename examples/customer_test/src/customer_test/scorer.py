from typing import Any, Literal

from customer_test.data_preperation import Task

# Status values of the runner contract:
# success = correct answer, failure = wrong answer, error = technical problem.


class Scorer:
    def __init__(self, task_list: list[Task]) -> None:
        self.task_list: list[Task] = task_list

    def status_for_task(
        self, task: Task, ai_response: Any
    ) -> Literal["success", "failure", "error"]:
        if not isinstance(ai_response, dict) or not isinstance(
            ai_response.get("response"), str
        ):
            return "error"
        if ai_response.get("response") == task.expected_response:
            return "success"
        return "failure"

    def score(self, ai_responses: list[Any]) -> float:
        score: int = 0
        total_score = len(self.task_list)
        if total_score == 0:
            raise ValueError("Cannot score a run with no tasks")

        for response, task in zip(ai_responses, self.task_list, strict=True):
            if self.status_for_task(task, response) == "success":
                score += 1

        final_score: float = score / total_score

        return final_score

    def status(self, ai_responses: list[Any]) -> str:
        if len(ai_responses) != len(self.task_list):
            raise ValueError(
                f"Expected {len(self.task_list)} AI responses, got {len(ai_responses)}"
            )
        for response, task in zip(ai_responses, self.task_list, strict=True):
            if self.status_for_task(task, response) == "error":
                return "error"

        if self.score(ai_responses) == 1:
            return "success"
        return "failure"
