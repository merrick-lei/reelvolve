import json


def plan_video(task, base):
    art = task['artifact']
    head = {k: task[k] for k in
            ('prompt', 'duration_seconds', 'aspect_ratio')}
    message = ['Task (JSON):\n' + json.dumps(head, ensure_ascii=False, indent=1),
               f'Reference images, in order ({len(task["reference_images"])}):']
    for k, path in enumerate(task['reference_images_jpeg'], 1):
        message += [f'Reference image {k}:',
                    base.image(base.workspace / path)]
    if art['proxy_sheet']:
        s = art['settings']
        message += [f'Proxy video from the scene stage ({art["delivery"]} delivery), '
                    f'{s["frames"]} frames at {s["fps"]} fps. 12 evenly spaced frames:',
                    base.image(base.workspace / art['proxy_sheet'])]
    else:
        message.append('There is no proxy video for this task.')
    message.append('Handoff from the scene stage:\n'
                   + (art['handoff_text'] or 'none'))
    message.append('Room for text: ' + json.dumps(task['char_budget']))
    message.append('Write the request and submit it.')
    out = base.run_agent(instruction=base.read('instruction.md'),
                         message=message)
    base.call('fallback', reason='agent session ended without a valid '
              f'submission: {out.get("status")}')
    return out
