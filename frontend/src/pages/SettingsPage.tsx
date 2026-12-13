import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { useNavigate } from "react-router-dom";

import Skeleton from "../components/Skeleton";
import { apiRequest } from "../telegram";

interface ReminderBefore {
    days: number;
    hours: number;
    minutes: number;
}

interface ProfileSettings {
    interests: string[];
    preferred_weekdays: number[];
    preferred_time: { start: string; end: string } | null;
    language: "ru" | "en";
    theme: "light" | "dark" | "system";
    timezone: string;
    date_format: "dmy_24h" | "dmy_12h" | "iso_24h";
    languages: string[];
    skills: string[];
    campuses: string[];
    off_campus: boolean;
    offsite: boolean;
    event_modes: ("online" | "offline")[];
    goal_hours_per_semester: number | null;
    goal_events_per_semester: number | null;
    goal_rating: number | null;
    notify_on_goal_achieved: boolean;
    show_photo: boolean;
    faculty: string | null;
    course: string | null;
    show_faculty: boolean;
    show_course: boolean;
    stats_visibility: "private" | "organizers" | "public";
    default_reminder_before: ReminderBefore | null;
}

const eventAreas = [
    { value: "organization", label: "Организация" },
    { value: "event_help", label: "Помощь на мероприятиях" },
    { value: "tech_support", label: "Техническая поддержка" },
    { value: "charity", label: "Благотворительность" },
];

const volunteerSkills = [
    { value: "photography_video", label: "Фото и видео" },
    { value: "equipment", label: "Оборудование" },
    { value: "organization", label: "Организация" },
    { value: "first_aid", label: "Первая помощь" },
    { value: "team_coordinator", label: "Координация команды" },
];

const weekdays = [
    "Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс",
];

const inputClass =
    "box-border min-w-0 max-w-full w-full rounded-xl border border-white/15 bg-black/15 px-3 py-2 text-base text-white";
const timeInputClass = `${inputClass} block min-h-11 appearance-none`;

function Section({ title, children }: { title: string; children: ReactNode }) {
    return (
        <section className="min-w-0 w-full rounded-2xl bg-sec p-3 text-white sm:p-4">
            <h2 className="mb-4 text-lg font-medium">{title}</h2>
            <div className="flex flex-col gap-4">{children}</div>
        </section>
    );
}

function CheckOption({
    label,
    checked,
    onChange,
}: {
    label: string;
    checked: boolean;
    onChange: (checked: boolean) => void;
}) {
    return (
        <label className="flex min-w-0 items-center gap-2 text-sm sm:gap-3">
            <input
                type="checkbox"
                checked={checked}
                onChange={(event) => onChange(event.target.checked)}
                className="size-4 shrink-0 accent-blue-300"
            />
            <span className="min-w-0 break-words">{label}</span>
        </label>
    );
}

function parseList(value: string): string[] {
    return [...new Set(value.split(/[,\n]/).map((item) => item.trim()).filter(Boolean))];
}

function toggleArrayValue<T extends string | number>(
    values: T[],
    value: T,
    checked: boolean,
): T[] {
    return checked
        ? [...new Set([...values, value])]
        : values.filter((item) => item !== value);
}

export default function SettingsPage() {
    const navigate = useNavigate();
    const [settings, setSettings] = useState<ProfileSettings | null>(null);
    const [loadingError, setLoadingError] = useState<string | null>(null);
    const [saveError, setSaveError] = useState<string | null>(null);
    const [saved, setSaved] = useState(false);
    const [saving, setSaving] = useState(false);

    useEffect(() => {
        const controller = new AbortController();
        apiRequest<ProfileSettings>("/me/settings", { signal: controller.signal })
            .then(setSettings)
            .catch((error: unknown) => {
                if (controller.signal.aborted) return;
                console.error(error);
                setLoadingError(error instanceof Error
                    ? error.message
                    : "Не удалось загрузить настройки.");
            });
        return () => controller.abort();
    }, []);

    function updateSetting<K extends keyof ProfileSettings>(
        key: K,
        value: ProfileSettings[K],
    ) {
        setSettings((current) => current ? { ...current, [key]: value } : current);
        setSaved(false);
        setSaveError(null);
    }

    async function saveSettings(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();
        if (!settings) return;

        const preferredTime = settings.preferred_time;
        const start = preferredTime?.start ?? "";
        const end = preferredTime?.end ?? "";
        if (Boolean(start) !== Boolean(end)) {
            setSaveError("Укажите оба значения времени или оставьте оба поля пустыми.");
            return;
        }

        const reminder = settings.default_reminder_before;
        if (reminder && reminder.days * 1440 + reminder.hours * 60 + reminder.minutes <= 0) {
            setSaveError("Напоминание должно быть больше нуля.");
            return;
        }

        setSaving(true);
        setSaved(false);
        setSaveError(null);
        try {
            const response = await apiRequest<{ settings: ProfileSettings }>(
                "/me/settings",
                {
                    method: "PATCH",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({
                        ...settings,
                        preferred_time: start && end ? preferredTime : null,
                    }),
                },
            );
            setSettings(response.settings);
            setSaved(true);
        } catch (error) {
            console.error(error);
            setSaveError(error instanceof Error
                ? error.message
                : "Не удалось сохранить настройки.");
        } finally {
            setSaving(false);
        }
    }

    if (loadingError) {
        return (
            <div className="flex flex-col gap-4 text-white">
                <h1 className="text-xl">Настройки профиля</h1>
                <p>{loadingError}</p>
                <button className="self-start rounded-xl bg-white/10 px-4 py-2" onClick={() => navigate("/")}>
                    Вернуться в профиль
                </button>
            </div>
        );
    }

    if (!settings) {
        return (
            <div className="flex w-full flex-col items-start gap-5 pb-4 text-white">
                <Skeleton className="h-5 w-24" />
                <Skeleton className="h-7 w-48" />
                {[0, 1, 2, 3].map((section) => (
                    <div key={section} className="w-full rounded-2xl bg-sec p-4">
                        <Skeleton className="mb-4 h-6 w-40" />
                        <div className="flex flex-col gap-4">
                            {[0, 1, 2].map((field) => (
                                <div key={field} className="flex flex-col gap-2">
                                    <Skeleton className="h-4 w-32" />
                                    <Skeleton className="h-11 w-full rounded-xl" />
                                </div>
                            ))}
                        </div>
                    </div>
                ))}
            </div>
        );
    }

    return (
        <div className="flex min-w-0 flex-col items-start gap-5 pb-4 text-white">
            <button
                type="button"
                onClick={() => navigate("/")}
                className="text-sm text-white/75"
            >
                ← Профиль
            </button>
            <h1 className="text-xl">Настройки профиля</h1>

            <form onSubmit={saveSettings} className="flex min-w-0 w-full flex-col gap-4">
                <Section title="Основные">
                    <label className="flex flex-col gap-2 text-sm">
                        Язык уведомлений
                        <select
                            className={inputClass}
                            value={settings.language}
                            onChange={(event) => updateSetting("language", event.target.value as ProfileSettings["language"])}
                        >
                            <option value="ru">Русский</option>
                            <option value="en">English</option>
                        </select>
                    </label>
                    <label className="flex flex-col gap-2 text-sm">
                        Часовой пояс
                        <input
                            className={inputClass}
                            value={settings.timezone}
                            onChange={(event) => updateSetting("timezone", event.target.value)}
                            placeholder="Europe/Moscow"
                        />
                    </label>
                    <label className="flex flex-col gap-2 text-sm">
                        Формат даты
                        <select
                            className={inputClass}
                            value={settings.date_format}
                            onChange={(event) => updateSetting("date_format", event.target.value as ProfileSettings["date_format"])}
                        >
                            <option value="dmy_24h">ДД.ММ.ГГГГ, 24 часа</option>
                            <option value="dmy_12h">ДД.ММ.ГГГГ, 12 часов</option>
                            <option value="iso_24h">ГГГГ-ММ-ДД, 24 часа</option>
                        </select>
                    </label>
                </Section>

                <Section title="Предпочтения для мероприятий">
                    <div className="flex flex-col gap-2">
                        <p className="text-sm">Интересы</p>
                        {eventAreas.map((option) => (
                            <CheckOption
                                key={option.value}
                                label={option.label}
                                checked={settings.interests.includes(option.value)}
                                onChange={(checked) => updateSetting(
                                    "interests",
                                    toggleArrayValue(settings.interests, option.value, checked),
                                )}
                            />
                        ))}
                    </div>
                    <div className="flex flex-col gap-2">
                        <p className="text-sm">Дни недели</p>
                        <div className="flex flex-wrap gap-3">
                            {weekdays.map((label, day) => (
                                <CheckOption
                                    key={day}
                                    label={label}
                                    checked={settings.preferred_weekdays.includes(day)}
                                    onChange={(checked) => updateSetting(
                                        "preferred_weekdays",
                                        toggleArrayValue(settings.preferred_weekdays, day, checked),
                                    )}
                                />
                            ))}
                        </div>
                    </div>
                    <div className="grid min-w-0 grid-cols-1 gap-3 sm:grid-cols-2">
                        <label className="flex min-w-0 flex-col gap-2 text-sm">
                            Удобное время с
                            <input
                                className={timeInputClass}
                                type="time"
                                value={settings.preferred_time?.start ?? ""}
                                onChange={(event) => updateSetting("preferred_time", {
                                    start: event.target.value,
                                    end: settings.preferred_time?.end ?? "",
                                })}
                            />
                        </label>
                        <label className="flex min-w-0 flex-col gap-2 text-sm">
                            до
                            <input
                                className={timeInputClass}
                                type="time"
                                value={settings.preferred_time?.end ?? ""}
                                onChange={(event) => updateSetting("preferred_time", {
                                    start: settings.preferred_time?.start ?? "",
                                    end: event.target.value,
                                })}
                            />
                        </label>
                    </div>
                    <div className="flex flex-col gap-2">
                        <p className="text-sm">Навыки</p>
                        {volunteerSkills.map((option) => (
                            <CheckOption
                                key={option.value}
                                label={option.label}
                                checked={settings.skills.includes(option.value)}
                                onChange={(checked) => updateSetting(
                                    "skills",
                                    toggleArrayValue(settings.skills, option.value, checked),
                                )}
                            />
                        ))}
                    </div>
                    <label className="flex flex-col gap-2 text-sm">
                        Языки (через запятую)
                        <textarea
                            className={inputClass}
                            rows={2}
                            value={settings.languages.join(", ")}
                            onChange={(event) => updateSetting("languages", parseList(event.target.value))}
                        />
                    </label>
                    <label className="flex flex-col gap-2 text-sm">
                        Кампусы (через запятую)
                        <textarea
                            className={inputClass}
                            rows={2}
                            value={settings.campuses.join(", ")}
                            onChange={(event) => updateSetting("campuses", parseList(event.target.value))}
                        />
                    </label>
                    <CheckOption
                        label="Рассматриваю мероприятия вне кампуса"
                        checked={settings.off_campus}
                        onChange={(checked) => updateSetting("off_campus", checked)}
                    />
                    <CheckOption
                        label="Рассматриваю выездные мероприятия"
                        checked={settings.offsite}
                        onChange={(checked) => updateSetting("offsite", checked)}
                    />
                    <div className="flex flex-col gap-2">
                        <p className="text-sm">Формат мероприятий</p>
                        {(["offline", "online"] as const).map((mode) => (
                            <CheckOption
                                key={mode}
                                label={mode === "offline" ? "Очно" : "Онлайн"}
                                checked={settings.event_modes.includes(mode)}
                                onChange={(checked) => updateSetting(
                                    "event_modes",
                                    toggleArrayValue(settings.event_modes, mode, checked),
                                )}
                            />
                        ))}
                    </div>
                </Section>

                <Section title="Цели и напоминания">
                    <label className="flex flex-col gap-2 text-sm">
                        Цель часов за семестр
                        <input
                            className={inputClass}
                            type="number"
                            min="0"
                            step="0.5"
                            value={settings.goal_hours_per_semester ?? ""}
                            onChange={(event) => updateSetting("goal_hours_per_semester", event.target.value === "" ? null : Number(event.target.value))}
                        />
                    </label>
                    <label className="flex flex-col gap-2 text-sm">
                        Цель мероприятий за семестр
                        <input
                            className={inputClass}
                            type="number"
                            min="0"
                            step="1"
                            value={settings.goal_events_per_semester ?? ""}
                            onChange={(event) => updateSetting("goal_events_per_semester", event.target.value === "" ? null : Number(event.target.value))}
                        />
                    </label>
                    <label className="flex flex-col gap-2 text-sm">
                        Цель рейтинга
                        <input
                            className={inputClass}
                            type="number"
                            min="0"
                            step="0.5"
                            value={settings.goal_rating ?? ""}
                            onChange={(event) => updateSetting("goal_rating", event.target.value === "" ? null : Number(event.target.value))}
                        />
                    </label>
                    <CheckOption
                        label="Уведомлять о достижении целей"
                        checked={settings.notify_on_goal_achieved}
                        onChange={(checked) => updateSetting("notify_on_goal_achieved", checked)}
                    />
                    <CheckOption
                        label="Использовать напоминание по умолчанию"
                        checked={settings.default_reminder_before !== null}
                        onChange={(checked) => updateSetting(
                            "default_reminder_before",
                            checked
                                ? settings.default_reminder_before ?? { days: 0, hours: 1, minutes: 0 }
                                : null,
                        )}
                    />
                    {settings.default_reminder_before && (
                        <div className="grid min-w-0 grid-cols-2 gap-3 sm:grid-cols-3">
                            {(["days", "hours", "minutes"] as const).map((unit) => (
                                <label key={unit} className="flex flex-col gap-2 text-sm">
                                    {unit === "days" ? "Дни" : unit === "hours" ? "Часы" : "Минуты"}
                                    <input
                                        className={inputClass}
                                        type="number"
                                        min="0"
                                        value={settings.default_reminder_before?.[unit] ?? 0}
                                        onChange={(event) => {
                                            const reminder = settings.default_reminder_before;
                                            if (!reminder) return;
                                            updateSetting("default_reminder_before", {
                                                ...reminder,
                                                [unit]: Number(event.target.value),
                                            });
                                        }}
                                    />
                                </label>
                            ))}
                        </div>
                    )}
                </Section>

                <Section title="Профиль и приватность">
                    <label className="flex flex-col gap-2 text-sm">
                        Факультет
                        <input
                            className={inputClass}
                            value={settings.faculty ?? ""}
                            onChange={(event) => updateSetting("faculty", event.target.value || null)}
                        />
                    </label>
                    <label className="flex flex-col gap-2 text-sm">
                        Курс
                        <input
                            className={inputClass}
                            value={settings.course ?? ""}
                            onChange={(event) => updateSetting("course", event.target.value || null)}
                        />
                    </label>
                    <CheckOption
                        label="Показывать фотографию в рейтинге"
                        checked={settings.show_photo}
                        onChange={(checked) => updateSetting("show_photo", checked)}
                    />
                    <CheckOption
                        label="Показывать факультет"
                        checked={settings.show_faculty}
                        onChange={(checked) => updateSetting("show_faculty", checked)}
                    />
                    <CheckOption
                        label="Показывать курс"
                        checked={settings.show_course}
                        onChange={(checked) => updateSetting("show_course", checked)}
                    />
                    <label className="flex flex-col gap-2 text-sm">
                        Видимость статистики в рейтинге
                        <select
                            className={inputClass}
                            value={settings.stats_visibility}
                            onChange={(event) => updateSetting("stats_visibility", event.target.value as ProfileSettings["stats_visibility"])}
                        >
                            <option value="private">Скрыта</option>
                            <option value="organizers">Организаторам</option>
                            <option value="public">Всем</option>
                        </select>
                    </label>
                </Section>

                {saveError && <p role="alert" className="text-red-200">{saveError}</p>}
                {saved && <p role="status" className="text-green-200">Настройки сохранены.</p>}
                <button
                    type="submit"
                    disabled={saving}
                    className="w-full rounded-xl bg-white/15 p-3 font-medium text-white disabled:opacity-50"
                >
                    {saving ? "Сохранение..." : "Сохранить настройки"}
                </button>
            </form>
        </div>
    );
}
