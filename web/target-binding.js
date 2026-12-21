// Both admin entry points share the same pending operation in this tab.
// Only the opaque operation number survives a reload, never the form fields.
export function targetBinding(user) {
  const key = "fdg.target." + JSON.stringify([user.tenant, user.id]);
  let operation = "";
  try {
    operation = sessionStorage.getItem(key) || "";
  } catch {
    // Storage may be disabled. In-page checks still use the same operation.
  }
  let stage = operation ? "check" : "new";
  let original = null;
  function remember(value) {
    const previous = operation;
    operation = value;
    try {
      if (value) sessionStorage.setItem(key, value);
      else if (sessionStorage.getItem(key) === previous)
        sessionStorage.removeItem(key);
    } catch {
      // See above.
    }
  }
  function reset() {
    remember("");
    stage = "new";
    original = null;
  }
  async function submit(api, values) {
    if (stage === "changed") {
      reset();
      return { review: true };
    }
    const checking = stage === "check";
    if (!checking && !original) {
      original = { name: values.name.trim(), kind: values.kind };
      if (!operation) remember(crypto.randomUUID());
    }
    const path = checking
      ? "/api/targets/receipt"
      : "/api/capabilities/targets";
    const body = { ...(!checking && original), operation_id: operation };
    let result;
    try {
      result = await api(path, {
        method: "POST",
        body,
        signal: AbortSignal.timeout(15000),
      });
      if (
        result?.operation_id !== operation ||
        result.tenant !== user.tenant ||
        result.actor !== user.id
      ) {
        throw Error();
      }
      if (checking && result.status === "missing") {
        stage = original ? "retry" : "refill";
        return {
          message: original
            ? "未查到本次绑定。请核对后按原申请重试。"
            : "未查到本次绑定。请重新填写原申请并核对。",
        };
      }
      if (checking && result.status === "changed" && result.id) {
        stage = "changed";
        return {
          message:
            "原实例 " +
            result.id +
            " 或授权已变更。请先核对目标实例，勿重复绑定。",
        };
      }
      if (
        result.status !== "recorded" ||
        typeof result.id !== "string" ||
        !result.id.startsWith("target_") ||
        typeof result.name !== "string" ||
        !result.name.trim() ||
        !["service", "business", "result"].includes(result.kind) ||
        result.mode !== (result.kind === "business" ? "full" : "io") ||
        (result.kind === "result" && result.active !== true) ||
        (original &&
          (result.kind !== original.kind || result.name !== original.name))
      )
        throw Error();
    } catch (error) {
      if (!checking && [400, 401, 403, 404, 422].includes(error?.status)) {
        reset();
        throw error;
      }
      stage = "check";
      return {
        message: checking
          ? "暂时无法核对绑定结果，请重新核对。"
          : "未能确认绑定结果，请先核对，勿重复提交。",
      };
    }
    reset();
    return { receipt: result };
  }
  return {
    submit,
    get locked() {
      return stage === "check" || stage === "retry" || stage === "changed";
    },
    get label() {
      if (stage === "changed") return "查看目标实例";
      return stage === "check"
        ? "核对绑定结果"
        : stage === "retry"
          ? "按原申请重试"
          : "";
    },
  };
}
