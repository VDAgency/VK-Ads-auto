// Фото и видео для рекламы: проверка до отправки и тексты отказов. Ограничения те же,
// что в `services/materials.py`: отказ посреди загрузки браузер показывает как обрыв связи.

import { ApiError } from "@/lib/api";

const MB = 1024 * 1024;
const MAX_PHOTO_BYTES = 10 * MB;
const MAX_VIDEO_BYTES = 150 * MB;
const MIN_PHOTO_SIDE = 600;
const MAX_PHOTO_PIXELS = 40_000_000;

/** К одной анкете. */
export const MAX_BRIEF_FILES = 10;

export const MATERIAL_ACCEPT = ".jpg,.jpeg,.png,.mp4,.mov";
export const MATERIAL_RULES =
  "Фото JPG или PNG до 10 МБ, не меньше 600 на 600 точек. Видео MP4 или MOV до 150 МБ.";

const TOO_SMALL = "Фото слишком маленькое: нужно не меньше 600 на 600 точек.";
const WRONG_TYPE = "Такой файл не подойдёт. Нужны фото JPG или PNG либо видео MP4 или MOV.";
const EMPTY = "Файл пустой. Выберите другой.";

export function formatBytes(bytes: number): string {
  if (bytes >= 1024 * MB) return `${(bytes / (1024 * MB)).toLocaleString("ru-RU")} ГБ`;
  if (bytes >= MB) {
    return `${(bytes / MB).toLocaleString("ru-RU", { maximumFractionDigits: 1 })} МБ`;
  }
  return `${Math.max(1, Math.round(bytes / 1024))} КБ`;
}

/** Что не так с файлом, или `null`, если его можно отправлять. */
export async function checkMaterial(file: File): Promise<string | null> {
  const extension = file.name.split(".").pop()?.toLowerCase() ?? "";
  const isPhoto = ["jpg", "jpeg", "png"].includes(extension);
  if (!isPhoto && !["mp4", "mov"].includes(extension)) return WRONG_TYPE;
  if (file.size === 0) return EMPTY;
  if (isPhoto) {
    if (file.size > MAX_PHOTO_BYTES) return "Фото больше 10 МБ. Уменьшите его и выберите снова.";
    try {
      const image = await createImageBitmap(file);
      const small = Math.min(image.width, image.height) < MIN_PHOTO_SIDE;
      const huge = image.width * image.height > MAX_PHOTO_PIXELS;
      image.close();
      if (small) return TOO_SMALL;
      if (huge) return "Фото слишком большое: больше 40 мегапикселей. Уменьшите его.";
    } catch {
      return "Не получилось открыть фото. Возможно, файл повреждён, выберите другой.";
    }
  } else if (file.size > MAX_VIDEO_BYTES) {
    return "Видео больше 150 МБ. Сократите или сожмите его и выберите снова.";
  }
  return null;
}

/** Отказ словами. `retry` — есть ли смысл отправить тот же файл ещё раз. */
type Refusal = { text: string; retry: boolean };

const REFUSALS: Record<string, Refusal> = {
  upload_interrupted: {
    text: "Связь прервалась или файл загружался дольше 30 минут. Повторите, лучше через Wi-Fi.",
    retry: true,
  },
  upload_token_invalid: {
    text: "Время на загрузку вышло. Добавьте файл в личном кабинете, в разделе «Материалы».",
    retry: false,
  },
  client_not_found: { text: "Личный кабинет не найден. Войдите ещё раз.", retry: false },
  brief_not_found: { text: "Анкета не найдена. Добавьте файл в личном кабинете.", retry: false },
  material_not_found: { text: "Этот файл уже удалён.", retry: false },
  client_archived: { text: "Личный кабинет закрыт, напишите специалисту.", retry: false },
  brief_limit: {
    text: "К анкете уже приложено 10 файлов, больше нельзя. Остальные добавьте в личном кабинете.",
    retry: false,
  },
  client_quota: {
    text: "Закончилось место: вместе файлы не должны превышать 1 ГБ. Удалите ненужные и повторите.",
    retry: true,
  },
  material_used: { text: "Файл уже взят в рекламу, удалить его нельзя.", retry: false },
  too_large: { text: "Файл слишком большой: фото до 10 МБ, видео до 150 МБ.", retry: false },
  unsupported_type: {
    text: "Файл повреждён или не подходит по типу. Нужны фото JPG или PNG либо видео MP4 или MOV.",
    retry: false,
  },
  empty_file: { text: EMPTY, retry: false },
  invalid_photo: { text: "Фото не подходит по размеру. Выберите другое.", retry: false },
  no_space: {
    text: "На сервере сейчас нет места. Повторите позже или напишите специалисту.",
    retry: true,
  },
};

/** Перевести ошибку загрузки или удаления в понятный текст. */
export function materialRefusal(error: unknown): Refusal {
  if (!(error instanceof ApiError)) {
    return { text: "Связь прервалась. Проверьте интернет и повторите.", retry: true };
  }
  const detail = error.detail;
  const { code, issues } =
    detail && typeof detail === "object"
      ? (detail as { code?: unknown; issues?: unknown })
      : { code: detail, issues: undefined };
  // Причины отказа по фото ядро пишет словами для клиента.
  if (code === "invalid_photo" && Array.isArray(issues) && issues.length > 0) {
    return { text: issues.join(" "), retry: false };
  }
  const known = typeof code === "string" ? REFUSALS[code] : undefined;
  if (known) return known;
  if (error.status === 403) return REFUSALS.client_archived;
  if (error.status === 401)
    return { text: "Вход больше не действует. Войдите ещё раз.", retry: false };
  if (error.status === 429) {
    return { text: "Слишком много файлов подряд. Подождите 10 минут и повторите.", retry: true };
  }
  return { text: "Не получилось. Попробуйте ещё раз чуть позже.", retry: true };
}
