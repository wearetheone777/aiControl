package com.aicontrol.app;

import android.content.Context;

import androidx.work.Worker;
import androidx.work.WorkerParameters;

/** 被系统叫醒时执行：拉起 Python 后端（如未运行）→ 补跑今天错过的任务 → 排下一个时间点。 */
public class DailyWorker extends Worker {
    static final String SLOT = "slot";

    public DailyWorker(Context context, WorkerParameters params) {
        super(context, params);
    }

    @Override
    public Result doWork() {
        String slot = getInputData().getString(SLOT);
        try {
            if (!PythonBridge.ensureStarted(getApplicationContext())) {
                // 起不来也保住作业链，下一个时间点再试
                Schedule.chain(getApplicationContext(), slot);
                return Result.failure();
            }
            PythonBridge.runDue();
        } catch (RuntimeException e) {
            return Result.retry();
        }
        Schedule.chain(getApplicationContext(), slot);
        return Result.success();
    }
}
