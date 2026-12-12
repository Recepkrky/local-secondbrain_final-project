import json
import os
from pathlib import Path
from threading import Lock
from typing import Any
    
import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

DEFAULT_PATH = Path(__file__).resolve().parents[1] / 'models/modernbert-zeroshot'


class ActivityClassifier:
    def __init__(self, model_dir: Path | None = None, inference_batch_size: int = 8,
                 max_length: int = 1024) -> None:
        if inference_batch_size < 1 or max_length < 32:
            raise ValueError('Invalid inference limits')
        self.model_dir = model_dir or Path(os.environ.get('SECOND_BRAIN_CLASSIFIER_PATH', DEFAULT_PATH))
        self.batch_size, self.max_length = inference_batch_size, max_length
        self._session = None
        self._lock = Lock()

    def _load(self) -> None:
        if self._session is not None:
            return
        config = json.loads((self.model_dir / 'config.json').read_text())
        labels = {str(label).lower(): int(index) for index, label in config['id2label'].items()}
        self.entailment = next(index for label, index in labels.items() if 'entail' in label and 'not' not in label)
        self.contradiction = next(index for label, index in labels.items() if 'contrad' in label or 'not_entail' in label)
        self.tokenizer = Tokenizer.from_file(str(self.model_dir / 'tokenizer.json'))
        self.tokenizer.enable_truncation(max_length=self.max_length, strategy='only_first')
        tokenizer_config = json.loads((self.model_dir / 'tokenizer_config.json').read_text())
        pad = tokenizer_config.get('pad_token', '[PAD]')
        if isinstance(pad, dict):
            pad = pad['content']
        pad_id = self.tokenizer.token_to_id(pad)
        if pad_id is None:
            raise ValueError('Tokenizer has no configured pad token')
        self.tokenizer.enable_padding(pad_id=pad_id, pad_token=pad)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        self._session = ort.InferenceSession(str(self.model_dir / 'onnx/model_int8.onnx'),
            sess_options=options, providers=['CPUExecutionProvider'])

    def score(self, activities: list[Any], contexts: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
        results: list[list[dict[str, Any]]] = [[] for _ in activities]
        if not contexts or not activities:
            return results
        with self._lock:
            self._load()
            pairs = [(i, context) for i in range(len(activities)) for context in contexts]
            for offset in range(0, len(pairs), self.batch_size):
                group = pairs[offset:offset + self.batch_size]
                encoded = self.tokenizer.encode_batch([(activities[i].classification_text(),
                    f"This user activity belongs to {c['name']}: {c.get('description') or ''}.") for i, c in group])
                feeds = {'input_ids': np.array([e.ids for e in encoded], dtype=np.int64),
                         'attention_mask': np.array([e.attention_mask for e in encoded], dtype=np.int64),
                         'token_type_ids': np.array([e.type_ids for e in encoded], dtype=np.int64)}
                inputs = {item.name for item in self._session.get_inputs()}
                logits = self._session.run(None, {k: v for k, v in feeds.items() if k in inputs})[0]
                if not np.isfinite(logits).all():
                    raise ValueError("Classifier returned non-finite logits")
                binary = logits[:, [self.contradiction, self.entailment]]
                binary = np.exp(binary - binary.max(axis=1, keepdims=True))
                scores = binary[:, 1] / binary.sum(axis=1)
                for (i, context), score in zip(group, scores):
                    results[i].append({'context_id': context['id'], 'name': context['name'], 'score': float(score)})
        return results


classifier = ActivityClassifier()
