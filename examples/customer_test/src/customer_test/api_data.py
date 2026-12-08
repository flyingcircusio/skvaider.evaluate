import os

from pydantic import BaseModel


class API_Data(BaseModel):
    model: str
    url: str

    @classmethod
    def from_environment(cls) -> API_Data:
        model_variable = "CUSTOMER_TEST_MODEL"
        url_variable = "CUSTOMER_TEST_URL"
        required_variables = [model_variable, url_variable]
        missing: list[str] = []
        for variable_name in required_variables:
            if not os.environ.get(variable_name, "").strip():
                missing.append(variable_name)

        if missing:
            missing_variables = ", ".join(missing)
            raise ValueError(
                f"Missing required environment variable(s): {missing_variables}"
            )

        return cls(
            model=os.environ[model_variable],
            url=os.environ[url_variable],
        )
