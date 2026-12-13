import { useEffect, useMemo, useState, type FormEvent } from "react";
import { useNavigate } from "react-router-dom";

import Skeleton from "../components/Skeleton";
import { apiRequest } from "../telegram";

interface AdminEvent {
    event_id: number;
    date: string;
    title: string;
    description: string;
    location: string | null;
    capacity: number | null;
    registered_count: number;
    volunteer_minutes: number;
    auto_announce: boolean;
    areas: string[];
    organizer_telegram_id: number | null;
    announcement_at: string | null;
    announcement_text: string | null;
}

interface EventForm {
    title: string;
    date: string;
    description: string;
    location: string;
    capacity: string;
    volunteer_hours: string;
    organizer_telegram_id: string;
    areas: string[];
    auto_announce: boolean;
    announcement_at: string;
    announcement_text: string;
}

interface ParticipantsData {
    event_id: number;
    volunteer_minutes: number;
    participants: {
        telegram_id: number;
        username?: string | null;
        first_name: string;
        hours_minutes: number | null;
        approved: boolean;
    }[];
}

interface BroadcastResult {
    batch_id: string;
    scheduled_at: string;
    deliveries: number;
}

const areas = [
    { value: "organization", label: "Организация" },
    { value: "event_help", label: "Помощь на мероприятиях" },
    { value: "tech_support", label: "Техническая поддержка" },
    { value: "charity", label: "Благотворительность" },
];

const inputClass =
    "box-border min-w-0 w-full max-w-full rounded-xl border border-white/15 bg-black/15 px-3 py-2 text-base text-white";
const dateTimeInputClass = `${inputClass} block min-h-11 appearance-none`;
const buttonClass =
    "rounded-xl border border-white/15 bg-white/10 px-4 py-2 text-sm text-white disabled:opacity-50";

function emptyEventForm(): EventForm {
    return {
        title: "",
        date: "",
        description: "",
        location: "",
        capacity: "",
        volunteer_hours: "0",
        organizer_telegram_id: "",
        areas: [],
        auto_announce: false,
        announcement_at: "",
        announcement_text: "",
    };
}

function toLocalDateTime(value: string | null | undefined): string {
    if (!value) return "";
    const date = parseApiDateTime(value);
    if (Number.isNaN(date.getTime())) return "";
    const localDate = new Date(date.getTime() - date.getTimezoneOffset() * 60_000);
    return localDate.toISOString().slice(0, 16);
}

function parseApiDateTime(value: string): Date {
    const hasTimezone = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(value);
    return new Date(hasTimezone ? value : `${value}Z`);
}

function toIsoDateTime(value: string): string | null {
    if (!value) return null;
    const date = new Date(value);
    return Number.isNaN(date.getTime()) ? null : date.toISOString();
}

function formatDate(value: string): string {
    return parseApiDateTime(value).toLocaleString("ru-RU", {
        dateStyle: "medium",
        timeStyle: "short",
    });
}

function getErrorMessage(error: unknown): string {
    return error instanceof Error ? error.message : "Не удалось выполнить запрос.";
}

export default function AdminPage() {
    const navigate = useNavigate();
    const [access, setAccess] = useState<"loading" | "denied" | "allowed">("loading");
    const [events, setEvents] = useState<AdminEvent[]>([]);
    const [activeTab, setActiveTab] = useState<"events" | "hours" | "broadcasts">("events");
    const [error, setError] = useState<string | null>(null);
    const [notice, setNotice] = useState<string | null>(null);

    const [eventForm, setEventForm] = useState<EventForm>(emptyEventForm);
    const [editingEventId, setEditingEventId] = useState<number | null>(null);
    const [savingEvent, setSavingEvent] = useState(false);

    const [hoursEventId, setHoursEventId] = useState("");
    const [participants, setParticipants] = useState<ParticipantsData | null>(null);
    const [participantsError, setParticipantsError] = useState<string | null>(null);
    const [hoursInputs, setHoursInputs] = useState<Record<number, string>>({});
    const [busyParticipantId, setBusyParticipantId] = useState<number | null>(null);
    const [hoursRefresh, setHoursRefresh] = useState(0);

    const [audience, setAudience] = useState<"all_users" | "event_registrants">("all_users");
    const [broadcastEventId, setBroadcastEventId] = useState("");
    const [broadcastAt, setBroadcastAt] = useState("");
    const [broadcastMessage, setBroadcastMessage] = useState("");
    const [sendingBroadcast, setSendingBroadcast] = useState(false);
    const [broadcastResult, setBroadcastResult] = useState<BroadcastResult | null>(null);
    const [broadcastStatus, setBroadcastStatus] = useState<Record<string, number> | null>(null);
    const [loadingStatus, setLoadingStatus] = useState(false);

    const orderedEvents = useMemo(
        () => [...events].sort(
            (left, right) => new Date(left.date).getTime() - new Date(right.date).getTime(),
        ),
        [events],
    );
    const selectedHoursEvent = events.find(
        (event) => String(event.event_id) === hoursEventId,
    );
    const currentParticipants = participants?.event_id === Number(hoursEventId)
        ? participants
        : null;

    useEffect(() => {
        const controller = new AbortController();
        async function load() {
            try {
                const dashboard = await apiRequest<{ is_admin: boolean }>(
                    "/me/dashboard",
                    { signal: controller.signal },
                );
                if (!dashboard.is_admin) {
                    setAccess("denied");
                    return;
                }
                const adminEvents = await apiRequest<AdminEvent[]>(
                    "/admin/events",
                    { signal: controller.signal },
                );
                if (controller.signal.aborted) return;
                setEvents(adminEvents);
                setHoursEventId((current) => current || String(adminEvents[0]?.event_id ?? ""));
                setBroadcastEventId((current) => current || String(adminEvents[0]?.event_id ?? ""));
                setAccess("allowed");
            } catch (loadError) {
                if (controller.signal.aborted) return;
                setError(getErrorMessage(loadError));
                setAccess("denied");
            }
        }
        void load();
        return () => controller.abort();
    }, []);

    useEffect(() => {
        if (activeTab !== "hours" || !hoursEventId) return;
        const controller = new AbortController();
        apiRequest<ParticipantsData>(`/events/${hoursEventId}/hours`, {
            signal: controller.signal,
        })
            .then((data) => {
                setParticipants(data);
                setHoursInputs(Object.fromEntries(
                    data.participants.map((participant) => [
                        participant.telegram_id,
                        String((participant.hours_minutes ?? data.volunteer_minutes) / 60),
                    ]),
                ));
            })
            .catch((loadError: unknown) => {
                if (controller.signal.aborted) return;
                setParticipantsError(getErrorMessage(loadError));
            });
        return () => controller.abort();
    }, [activeTab, hoursEventId, hoursRefresh]);

    async function reloadEvents() {
        const refreshed = await apiRequest<AdminEvent[]>("/admin/events");
        setEvents(refreshed);
        return refreshed;
    }

    function editEvent(event: AdminEvent) {
        setEditingEventId(event.event_id);
        setEventForm({
            title: event.title,
            date: toLocalDateTime(event.date),
            description: event.description,
            location: event.location ?? "",
            capacity: event.capacity === null ? "" : String(event.capacity),
            volunteer_hours: String(event.volunteer_minutes / 60),
            organizer_telegram_id: event.organizer_telegram_id === null
                ? ""
                : String(event.organizer_telegram_id),
            areas: event.areas ?? [],
            auto_announce: event.auto_announce,
            announcement_at: toLocalDateTime(event.announcement_at ?? event.date),
            announcement_text: event.announcement_text ?? "",
        });
        setError(null);
        setNotice(null);
        window.scrollTo({ top: 0, behavior: "smooth" });
    }

    function resetEventForm() {
        setEditingEventId(null);
        setEventForm(emptyEventForm());
    }

    async function saveEvent(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();
        setError(null);
        setNotice(null);

        const date = toIsoDateTime(eventForm.date);
        const announcementAt = eventForm.auto_announce
            ? toIsoDateTime(eventForm.announcement_at)
            : null;
        const volunteerHours = Number(eventForm.volunteer_hours);
        const volunteerMinutes = Math.round(volunteerHours * 60);
        const capacity = eventForm.capacity.trim() === ""
            ? null
            : Number(eventForm.capacity);
        const organizerTelegramId = eventForm.organizer_telegram_id.trim() === ""
            ? null
            : Number(eventForm.organizer_telegram_id);

        if (!eventForm.title.trim() || !date) {
            setError("Укажите название и корректную дату мероприятия.");
            return;
        }
        if (
            !Number.isFinite(volunteerHours)
            || volunteerHours < 0
            || volunteerMinutes % 15 !== 0
        ) {
            setError("Часы волонтёрства должны быть неотрицательными с шагом 0,25.");
            return;
        }
        if (
            capacity !== null
            && (!Number.isInteger(capacity) || capacity <= 0)
        ) {
            setError("Вместимость должна быть положительным целым числом.");
            return;
        }
        if (
            organizerTelegramId !== null
            && (!Number.isSafeInteger(organizerTelegramId) || organizerTelegramId <= 0)
        ) {
            setError("Telegram ID организатора должен быть положительным целым числом.");
            return;
        }
        if (eventForm.auto_announce && !announcementAt) {
            setError("Укажите дату и время автоматического анонса.");
            return;
        }

        const payload = {
            title: eventForm.title.trim(),
            date,
            description: eventForm.description.trim(),
            location: eventForm.location.trim() || null,
            capacity,
            organizer_telegram_id: organizerTelegramId,
            volunteer_minutes: volunteerMinutes,
            auto_announce: eventForm.auto_announce,
            announcement_at: announcementAt,
            announcement_text: eventForm.auto_announce
                ? eventForm.announcement_text.trim() || null
                : null,
            areas: eventForm.areas,
        };

        setSavingEvent(true);
        try {
            await apiRequest(
                editingEventId === null
                    ? "/events"
                    : `/events/${editingEventId}`,
                {
                    method: editingEventId === null ? "POST" : "PATCH",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify(payload),
                },
            );
            setNotice(editingEventId === null
                ? "Мероприятие создано."
                : "Изменения мероприятия сохранены.");
            resetEventForm();
            try {
                await reloadEvents();
            } catch (reloadError) {
                setError(`Сохранено, но список мероприятий не обновился: ${getErrorMessage(reloadError)}`);
            }
        } catch (saveError) {
            setError(getErrorMessage(saveError));
        } finally {
            setSavingEvent(false);
        }
    }

    async function updateVolunteerHours(
        telegramId: number,
        approved: boolean,
    ) {
        if (!hoursEventId) return;
        setError(null);
        setNotice(null);
        setBusyParticipantId(telegramId);
        try {
            if (approved) {
                await apiRequest(
                    `/events/${hoursEventId}/hours/${telegramId}`,
                    { method: "DELETE" },
                );
                setNotice("Подтверждение часов отозвано.");
            } else {
                const hours = Number(hoursInputs[telegramId] ?? "0");
                const minutes = Math.round(hours * 60);
                if (!Number.isFinite(hours) || hours <= 0 || minutes % 15 !== 0) {
                    setError("Укажите часы больше нуля с шагом 0,25.");
                    return;
                }
                await apiRequest(
                    `/events/${hoursEventId}/hours`,
                    {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({
                            telegram_id: telegramId,
                            hours_minutes: minutes,
                        }),
                    },
                );
                setNotice(`Подтверждено ${hours} ч.`);
            }
            setHoursRefresh((current) => current + 1);
        } catch (updateError) {
            setError(getErrorMessage(updateError));
        } finally {
            setBusyParticipantId(null);
        }
    }

    async function sendBroadcast(event: FormEvent<HTMLFormElement>) {
        event.preventDefault();
        setError(null);
        setNotice(null);
        const scheduledAt = toIsoDateTime(broadcastAt);
        if (!broadcastMessage.trim()) {
            setError("Введите текст сообщения.");
            return;
        }
        if (broadcastAt && !scheduledAt) {
            setError("Проверьте дату и время отправки.");
            return;
        }
        if (audience === "event_registrants" && (!broadcastEventId || !scheduledAt)) {
            setError("Для напоминания участникам выберите мероприятие и время отправки.");
            return;
        }

        setSendingBroadcast(true);
        setBroadcastResult(null);
        setBroadcastStatus(null);
        try {
            const result = await apiRequest<BroadcastResult>("/broadcasts", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    message: broadcastMessage.trim(),
                    audience,
                    event_id: audience === "event_registrants"
                        ? Number(broadcastEventId)
                        : null,
                    ...(scheduledAt ? { send_at: scheduledAt } : {}),
                }),
            });
            setBroadcastResult(result);
            setBroadcastMessage("");
            setNotice(
                `Сообщение поставлено в очередь. Получателей на момент создания: ${result.deliveries}.`,
            );
            try {
                const status = await apiRequest<{
                    batch_id: string;
                    status: Record<string, number>;
                }>(`/broadcasts/${result.batch_id}`);
                setBroadcastStatus(status.status);
            } catch (statusError) {
                setError(`Сообщение создано, но статус пока не загрузился: ${getErrorMessage(statusError)}`);
            }
        } catch (sendError) {
            setError(getErrorMessage(sendError));
        } finally {
            setSendingBroadcast(false);
        }
    }

    async function refreshBroadcastStatus() {
        if (!broadcastResult) return;
        setLoadingStatus(true);
        setError(null);
        try {
            const status = await apiRequest<{
                batch_id: string;
                status: Record<string, number>;
            }>(`/broadcasts/${broadcastResult.batch_id}`);
            setBroadcastStatus(status.status);
        } catch (statusError) {
            setError(getErrorMessage(statusError));
        } finally {
            setLoadingStatus(false);
        }
    }

    if (access === "loading") {
        return (
            <div className="flex w-full flex-col gap-5 pb-4 text-white">
                <Skeleton className="h-5 w-20" />
                <Skeleton className="h-7 w-56" />
                <div className="grid grid-cols-3 gap-2">
                    {[0, 1, 2].map((tab) => (
                        <Skeleton key={tab} className="h-9 rounded-xl" />
                    ))}
                </div>
                <div className="rounded-2xl bg-sec p-4">
                    <Skeleton className="mb-4 h-6 w-52" />
                    <div className="flex flex-col gap-4">
                        {[0, 1, 2, 3].map((field) => (
                            <div key={field} className="flex flex-col gap-2">
                                <Skeleton className="h-4 w-28" />
                                <Skeleton className="h-11 w-full rounded-xl" />
                            </div>
                        ))}
                    </div>
                </div>
            </div>
        );
    }
    if (access === "denied") {
        return (
            <div className="flex flex-col gap-4 text-white">
                <h1 className="text-xl">Администрирование</h1>
                <p role="alert">
                    {error ?? "Доступ закрыт. Добавьте свой Telegram ID в ADMIN_IDS."}
                </p>
                <button type="button" className={buttonClass} onClick={() => navigate("/")}>
                    Вернуться в профиль
                </button>
            </div>
        );
    }

    return (
        <div className="flex w-full min-w-0 max-w-full flex-col gap-5 pb-4 text-white">
            <button type="button" className="self-start text-sm text-white/75" onClick={() => navigate("/")}>
                ← Профиль
            </button>
            <h1 className="text-xl">Администрирование</h1>

            <div className="grid grid-cols-3 gap-2">
                {([
                    ["events", "События"],
                    ["hours", "Часы"],
                    ["broadcasts", "Рассылки"],
                ] as const).map(([tab, title]) => (
                    <button
                        key={tab}
                        type="button"
                        onClick={() => {
                            setActiveTab(tab);
                            setError(null);
                            setNotice(null);
                        }}
                        className={`rounded-xl px-2 py-2 text-xs ${
                            activeTab === tab ? "bg-white/25 text-white" : "bg-white/10 text-white/75"
                        }`}
                    >
                        {title}
                    </button>
                ))}
            </div>

            {error && <p role="alert" className="rounded-xl bg-red-900/40 p-3 text-sm">{error}</p>}
            {notice && <p role="status" className="rounded-xl bg-blue-900/30 p-3 text-sm">{notice}</p>}

            {activeTab === "events" && (
                <>
                    <section className="w-full min-w-0 max-w-full rounded-2xl bg-sec p-4">
                        <h2 className="mb-4 text-lg">
                            {editingEventId === null ? "Создать мероприятие" : "Изменить мероприятие"}
                        </h2>
                        <form className="flex w-full min-w-0 max-w-full flex-col gap-4" onSubmit={saveEvent}>
                            <label className="flex flex-col gap-2 text-sm">
                                Название
                                <input
                                    className={inputClass}
                                    maxLength={200}
                                    required
                                    value={eventForm.title}
                                    onChange={(event) => setEventForm({
                                        ...eventForm,
                                        title: event.target.value,
                                    })}
                                />
                            </label>
                            <label className="flex flex-col gap-2 text-sm">
                                Дата и время
                                <input
                                    className={dateTimeInputClass}
                                    type="datetime-local"
                                    required
                                    value={eventForm.date}
                                    onChange={(event) => setEventForm({
                                        ...eventForm,
                                        date: event.target.value,
                                    })}
                                />
                            </label>
                            <label className="flex flex-col gap-2 text-sm">
                                Описание
                                <textarea
                                    className={inputClass}
                                    rows={3}
                                    value={eventForm.description}
                                    onChange={(event) => setEventForm({
                                        ...eventForm,
                                        description: event.target.value,
                                    })}
                                />
                            </label>
                            <label className="flex flex-col gap-2 text-sm">
                                Место
                                <input
                                    className={inputClass}
                                    maxLength={200}
                                    value={eventForm.location}
                                    onChange={(event) => setEventForm({
                                        ...eventForm,
                                        location: event.target.value,
                                    })}
                                />
                            </label>
                            <div className="grid grid-cols-2 gap-3">
                                <label className="flex flex-col gap-2 text-sm">
                                    Лимит участников
                                    <input
                                        className={inputClass}
                                        type="number"
                                        min="1"
                                        step="1"
                                        placeholder="Без лимита"
                                        value={eventForm.capacity}
                                        onChange={(event) => setEventForm({
                                            ...eventForm,
                                            capacity: event.target.value,
                                        })}
                                    />
                                </label>
                                <label className="flex flex-col gap-2 text-sm">
                                    Часы за участие
                                    <input
                                        className={inputClass}
                                        type="number"
                                        min="0"
                                        step="0.25"
                                        value={eventForm.volunteer_hours}
                                        onChange={(event) => setEventForm({
                                            ...eventForm,
                                            volunteer_hours: event.target.value,
                                        })}
                                    />
                                </label>
                            </div>
                            <label className="flex flex-col gap-2 text-sm">
                                Telegram ID организатора (необязательно)
                                <input
                                    className={inputClass}
                                    type="number"
                                    min="1"
                                    step="1"
                                    value={eventForm.organizer_telegram_id}
                                    onChange={(event) => setEventForm({
                                        ...eventForm,
                                        organizer_telegram_id: event.target.value,
                                    })}
                                />
                            </label>

                            <fieldset className="flex flex-col gap-2 text-sm">
                                <legend className="mb-2">Направления</legend>
                                {areas.map((area) => (
                                    <label key={area.value} className="flex items-center gap-2">
                                        <input
                                            type="checkbox"
                                            className="size-4 accent-blue-300"
                                            checked={eventForm.areas.includes(area.value)}
                                            onChange={(change) => setEventForm({
                                                ...eventForm,
                                                areas: change.target.checked
                                                    ? [...eventForm.areas, area.value]
                                                    : eventForm.areas.filter((value) => value !== area.value),
                                            })}
                                        />
                                        {area.label}
                                    </label>
                                ))}
                            </fieldset>

                            <div className="rounded-xl border border-white/10 p-3">
                                <label className="flex items-start gap-2 text-sm">
                                    <input
                                        type="checkbox"
                                        className="mt-0.5 size-4 shrink-0 accent-blue-300"
                                        checked={eventForm.auto_announce}
                                        onChange={(change) => setEventForm({
                                            ...eventForm,
                                            auto_announce: change.target.checked,
                                        })}
                                    />
                                    <span>Автоматически отправить анонс подходящим волонтёрам</span>
                                </label>
                                {eventForm.auto_announce && (
                                    <div className="mt-3 flex flex-col gap-3">
                                        <label className="flex flex-col gap-2 text-sm">
                                            Время отправки
                                            <input
                                                className={dateTimeInputClass}
                                                type="datetime-local"
                                                required
                                                value={eventForm.announcement_at}
                                                onChange={(event) => setEventForm({
                                                    ...eventForm,
                                                    announcement_at: event.target.value,
                                                })}
                                            />
                                        </label>
                                        <label className="flex flex-col gap-2 text-sm">
                                            Текст анонса (необязательно)
                                            <textarea
                                                className={inputClass}
                                                rows={3}
                                                maxLength={4000}
                                                value={eventForm.announcement_text}
                                                onChange={(event) => setEventForm({
                                                    ...eventForm,
                                                    announcement_text: event.target.value,
                                                })}
                                            />
                                        </label>
                                    </div>
                                )}
                            </div>

                            <div className="flex flex-wrap gap-2">
                                <button type="submit" className={buttonClass} disabled={savingEvent}>
                                    {savingEvent ? "Сохраняю…" : editingEventId === null
                                        ? "Создать мероприятие"
                                        : "Сохранить изменения"}
                                </button>
                                {editingEventId !== null && (
                                    <button
                                        type="button"
                                        className={buttonClass}
                                        onClick={resetEventForm}
                                    >
                                        Отмена
                                    </button>
                                )}
                            </div>
                        </form>
                    </section>

                    <section className="w-full min-w-0 max-w-full rounded-2xl bg-sec p-4">
                        <h2 className="mb-3 text-lg">Мероприятия</h2>
                        {orderedEvents.length ? (
                            <div className="flex flex-col gap-3">
                                {orderedEvents.map((event) => (
                                    <article key={event.event_id} className="min-w-0 rounded-xl bg-black/10 p-3">
                                        <h3 className="font-medium">{event.title}</h3>
                                        <p className="mt-1 text-sm text-white/70">{formatDate(event.date)}</p>
                                        <p className="text-sm text-white/70">
                                            Записано: {event.registered_count}
                                            {event.capacity === null ? "" : ` / ${event.capacity}`}
                                            {" · "}{event.volunteer_minutes / 60} ч
                                        </p>
                                        <p className="text-xs text-white/60">
                                            {event.auto_announce
                                                ? `Анонс: ${event.announcement_at ? formatDate(event.announcement_at) : "сразу"}`
                                                : "Автоанонс выключен"}
                                        </p>
                                        <div className="mt-3 flex flex-wrap gap-2">
                                            <button
                                                type="button"
                                                className={buttonClass}
                                                onClick={() => editEvent(event)}
                                            >
                                                Изменить
                                            </button>
                                            <button
                                                type="button"
                                                className={buttonClass}
                                                onClick={() => {
                                                    setHoursEventId(String(event.event_id));
                                                    setParticipants(null);
                                                    setParticipantsError(null);
                                                    setActiveTab("hours");
                                                }}
                                            >
                                                Часы участников
                                            </button>
                                        </div>
                                    </article>
                                ))}
                            </div>
                        ) : (
                            <p className="text-sm text-white/70">Мероприятий пока нет.</p>
                        )}
                    </section>
                </>
            )}

            {activeTab === "hours" && (
                <section className="w-full min-w-0 max-w-full rounded-2xl bg-sec p-4">
                    <h2 className="mb-3 text-lg">Подтверждение часов</h2>
                    <label className="flex flex-col gap-2 text-sm">
                        Мероприятие
                        <select
                            className={inputClass}
                            value={hoursEventId}
                            onChange={(event) => {
                                setHoursEventId(event.target.value);
                                setParticipants(null);
                                setParticipantsError(null);
                            }}
                        >
                            {orderedEvents.map((event) => (
                                <option key={event.event_id} value={event.event_id}>
                                    {formatDate(event.date)} — {event.title}
                                </option>
                            ))}
                        </select>
                    </label>
                    {!orderedEvents.length && (
                        <p className="mt-3 text-sm text-white/70">Мероприятий пока нет.</p>
                    )}
                    {selectedHoursEvent && (
                        <p className="mt-2 text-xs text-white/60">
                            По умолчанию за мероприятие начисляется {selectedHoursEvent.volunteer_minutes / 60} ч.
                        </p>
                    )}
                    {selectedHoursEvent && (
                        <p className="mt-2 text-xs text-white/60">
                            Подтверждать часы можно после начала мероприятия.
                        </p>
                    )}
                    {participantsError && (
                        <p role="alert" className="mt-3 text-sm text-red-200">{participantsError}</p>
                    )}
                    {orderedEvents.length > 0 && !currentParticipants && !participantsError ? (
                        <div className="mt-4 flex flex-col gap-3">
                            {[0, 1, 2].map((participant) => (
                                <div
                                    key={participant}
                                    className="flex flex-col gap-3 rounded-xl bg-black/10 p-3"
                                >
                                    <Skeleton className="h-5 w-40" />
                                    <Skeleton className="h-4 w-36" />
                                    <div className="grid grid-cols-[minmax(0,1fr)_auto] gap-2">
                                        <Skeleton className="h-11 rounded-xl" />
                                        <Skeleton className="h-11 w-28 rounded-xl" />
                                    </div>
                                </div>
                            ))}
                        </div>
                    ) : currentParticipants?.participants.length ? (
                        <div className="mt-4 flex flex-col gap-3">
                            {currentParticipants.participants.map((participant) => (
                                <div
                                    key={participant.telegram_id}
                                    className="flex min-w-0 flex-col gap-3 rounded-xl bg-black/10 p-3"
                                >
                                    <div>
                                        <p className="break-words font-medium">
                                            {participant.username
                                                ? `@${participant.username}`
                                                : participant.first_name}
                                        </p>
                                        <p className="text-xs text-white/60">
                                            {participant.approved
                                                ? `Подтверждено: ${(participant.hours_minutes ?? 0) / 60} ч`
                                                : "Часы ещё не подтверждены"}
                                        </p>
                                    </div>
                                    {participant.approved ? (
                                        <button
                                            type="button"
                                            className={buttonClass}
                                            disabled={busyParticipantId === participant.telegram_id}
                                            onClick={() => updateVolunteerHours(participant.telegram_id, true)}
                                        >
                                            Отозвать часы
                                        </button>
                                    ) : (
                                        <div className="grid grid-cols-[minmax(0,1fr)_auto] items-end gap-2">
                                            <label className="flex flex-col gap-2 text-xs">
                                                Часы
                                                <input
                                                    className={inputClass}
                                                    type="number"
                                                    min="0.25"
                                                    step="0.25"
                                                    value={hoursInputs[participant.telegram_id] ?? ""}
                                                    onChange={(event) => setHoursInputs({
                                                        ...hoursInputs,
                                                        [participant.telegram_id]: event.target.value,
                                                    })}
                                                />
                                            </label>
                                            <button
                                                type="button"
                                                className={buttonClass}
                                                disabled={busyParticipantId === participant.telegram_id}
                                                onClick={() => updateVolunteerHours(participant.telegram_id, false)}
                                            >
                                                Подтвердить
                                            </button>
                                        </div>
                                    )}
                                </div>
                            ))}
                        </div>
                    ) : currentParticipants ? (
                        <p className="mt-3 text-sm text-white/70">
                            Для этого мероприятия пока нет записавшихся.
                        </p>
                    ) : null}
                </section>
            )}

            {activeTab === "broadcasts" && (
                <section className="w-full min-w-0 max-w-full rounded-2xl bg-sec p-4">
                    <h2 className="mb-3 text-lg">Рассылка и напоминания</h2>
                    <form className="flex w-full min-w-0 max-w-full flex-col gap-4" onSubmit={sendBroadcast}>
                        <label className="flex flex-col gap-2 text-sm">
                            Кому отправить
                            <select
                                className={inputClass}
                                value={audience}
                                onChange={(event) => setAudience(
                                    event.target.value as "all_users" | "event_registrants",
                                )}
                            >
                                <option value="all_users">Всем волонтёрам</option>
                                <option value="event_registrants">Записавшимся на мероприятие</option>
                            </select>
                        </label>
                        {audience === "event_registrants" && (
                            <>
                                <label className="flex flex-col gap-2 text-sm">
                                    Мероприятие
                                    <select
                                        className={inputClass}
                                        value={broadcastEventId}
                                        onChange={(event) => setBroadcastEventId(event.target.value)}
                                        required
                                    >
                                        <option value="">Выберите мероприятие</option>
                                        {orderedEvents.map((event) => (
                                            <option key={event.event_id} value={event.event_id}>
                                                {formatDate(event.date)} — {event.title}
                                            </option>
                                        ))}
                                    </select>
                                </label>
                                <p className="text-xs text-white/60">
                                    Это автоматическое напоминание: получатели фиксируются при создании рассылки.
                                </p>
                            </>
                        )}
                        <label className="flex flex-col gap-2 text-sm">
                            Время отправки{audience === "event_registrants" ? "" : " (пусто — отправить сейчас)"}
                            <input
                                className={dateTimeInputClass}
                                type="datetime-local"
                                required={audience === "event_registrants"}
                                value={broadcastAt}
                                onChange={(event) => setBroadcastAt(event.target.value)}
                            />
                        </label>
                        <label className="flex flex-col gap-2 text-sm">
                            Текст сообщения
                            <textarea
                                className={inputClass}
                                rows={5}
                                maxLength={4000}
                                required
                                value={broadcastMessage}
                                onChange={(event) => setBroadcastMessage(event.target.value)}
                            />
                            <span className="text-right text-xs text-white/50">
                                {broadcastMessage.length}/4000
                            </span>
                        </label>
                        <button type="submit" className={buttonClass} disabled={sendingBroadcast}>
                            {sendingBroadcast ? "Ставлю в очередь…" : "Отправить / запланировать"}
                        </button>
                    </form>

                    {broadcastResult && (
                        <div className="mt-4 rounded-xl bg-black/10 p-3 text-sm">
                            <p>Пакет: <code>{broadcastResult.batch_id}</code></p>
                            <p>Запланировано: {formatDate(broadcastResult.scheduled_at)}</p>
                            <p>Получателей: {broadcastResult.deliveries}</p>
                            {broadcastStatus && (
                                <p className="mt-1">
                                    Статус: {Object.entries(broadcastStatus)
                                        .map(([status, count]) => `${status}: ${count}`)
                                        .join(" · ")}
                                </p>
                            )}
                            <button
                                type="button"
                                className={`${buttonClass} mt-3`}
                                disabled={loadingStatus}
                                onClick={refreshBroadcastStatus}
                            >
                                {loadingStatus ? "Обновляю…" : "Обновить статус"}
                            </button>
                        </div>
                    )}
                </section>
            )}
        </div>
    );
}
