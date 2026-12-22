(ns example
  (:require [clj-http.client :as client]
            [clj-http.conn-mgr :as conn-mgr]))

;; regular-scheme-registry is gone in newer versions of clj-http 3, so an upgrade would break this.
(defn download [url]
  (let [manager (conn-mgr/make-regular-conn-manager {:registry conn-mgr/regular-scheme-registry})]
    (:body (client/get url {:connection-manager manager}))))
