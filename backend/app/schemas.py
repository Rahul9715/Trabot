from pydantic import BaseModel, ConfigDict, Field

class StrictModel(BaseModel):
    """Refuses NaN and Infinity, which would switch off any limit they are compared with."""
    model_config = ConfigDict(allow_inf_nan=False)

class ResearchRequest(StrictModel):
    market_context: str = Field(default="Multi-asset research request.", min_length=1, max_length=15000)
    question: str = "Identify market regime, risks, sectors to watch and conditional trade setups. Do not invent prices or claim certainty."
    asset_class: str = Field(default="both", max_length=40)
    region: str = Field(default="", max_length=200)
    instruments: str = Field(default="", max_length=1000)
    horizon: str = Field(default="intraday", max_length=20)
