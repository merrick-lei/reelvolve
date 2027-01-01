import json


def build_proxy(task, base):
    head = {k: task[k] for k in
            ('prompt', 'duration_seconds', 'aspect_ratio')}
    message = ['Task (JSON):\n' + json.dumps(head, ensure_ascii=False, indent=1),
               f'Reference images, in order ({len(task["reference_images"])}); '
               'files are in refs/:']
    for k, path in enumerate(task['reference_images_jpeg'], 1):
        message += [f'Reference image {k}:',
                    base.image(base.workspace / path)]
    message.append('Make the proxy video and deliver it.')
    return base.run_agent(instruction=base.read('instruction.md'),
                          message=message)
