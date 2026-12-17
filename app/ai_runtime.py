import time
from types import SimpleNamespace


async def complete_stream(client, request, on_text):
    stream = await client.chat.completions.create(
        **request, stream=True, stream_options={"include_usage": True}
    )
    if not hasattr(stream, "__aiter__"):
        return stream
    text = ""
    last = 0
    usage = finish = generation = None
    model = request["model"]
    try:
        async for part in stream:
            generation = part.id or generation
            model = part.model or model
            usage = getattr(part, "usage", None) or usage
            if not part.choices:
                continue
            choice = part.choices[0]
            finish = choice.finish_reason or finish
            visible = getattr(choice.delta, "content", None)
            if not isinstance(visible, str) or not visible:
                continue
            text += visible
            if time.monotonic() - last >= .12:
                last = time.monotonic()
                await on_text(text)
    finally:
        await stream.close()
    if not finish:
        raise InterruptedError("Incomplete model response")
    return SimpleNamespace(id=generation, model=model, usage=usage, choices=[
        SimpleNamespace(message=SimpleNamespace(content=text), finish_reason=finish)
    ])
