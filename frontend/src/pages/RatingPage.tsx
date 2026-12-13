import { useEffect, useState } from "react";

import TopThreeRating from "../components/TopThreeRating";
import RatingNode from "../components/RatingNode";
import { apiRequest } from "../telegram";

interface UserData {
    rank: number;
    telegram_id: number;
    username: string | null;
    first_name: string;
    score: number;
    photo_url: string | null;
    faculty: string | null;
    course: string | null;
}

export default function RatingPage() {
    const [data, setData] = useState<UserData[] | null>(null);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        const controller = new AbortController();
        apiRequest<UserData[]>("/me/rating", { signal: controller.signal })
            .then(setData)
            .catch((requestError: unknown) => {
                if (controller.signal.aborted) return;
                console.error(requestError);
                setError(requestError instanceof Error
                    ? requestError.message
                    : "Не удалось загрузить таблицу рейтинга.");
            });
        return () => controller.abort();
    }, []);

    return (
        <div className="flex flex-col items-start gap-6">
            <h1 className="text-xl text-white">Таблица рейтинга</h1>
            {error ? (
                <p role="alert" className="text-white">{error}</p>
            ) : data === null ? (
                <p className="text-white">Загрузка рейтинга...</p>
            ) : data.length === 0 ? (
                <p className="text-white">Пока нет участников с открытой статистикой.</p>
            ) : (
                <TopThreeRating users={data} />
            )}
            <div className="w-full">
                {data?.map((user) => (
                    <RatingNode
                        key={user.telegram_id}
                        place={user.rank}
                        nickname={user.username
                            ? `@${user.username}`
                            : user.first_name}
                        avatar={user.photo_url ?? undefined}
                        score={user.score}
                        faculty={user.faculty}
                        course={user.course}
                    />
                ))}
            </div>
        </div>
    )
}